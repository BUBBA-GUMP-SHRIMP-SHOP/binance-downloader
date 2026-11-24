use crate::gain;
use rocket::serde::Serialize;
use rocket::tokio::{
    io::{AsyncRead, ReadBuf},
    sync::mpsc,
    task::JoinHandle,
};
use std::{
    future::Future,
    io,
    pin::Pin,
    task::{Context, Poll},
};

#[derive(Clone, Copy)]
pub(crate) enum OutputFormat {
    Csv,
    Jsonl { carry_forward: bool, gain: bool },
}

#[derive(Clone, Serialize)]
#[serde(crate = "rocket::serde")]
struct KlineJson {
    open_time: u64,
    interpolated: f64,
    open: serde_json::Number,
    high: serde_json::Number,
    low: serde_json::Number,
    close: serde_json::Number,
    volume: serde_json::Number,
}

impl KlineJson {
    fn parse(line: &str) -> io::Result<Self> {
        let mut fields = line.split(',');
        let open_time = fields
            .next()
            .unwrap_or("")
            .parse::<u64>()
            .map_err(io::Error::other)?;
        let mut number = || -> io::Result<serde_json::Number> {
            fields
                .next()
                .ok_or_else(|| io::Error::other("missing kline column"))?
                .parse()
                .map_err(io::Error::other)
        };
        Ok(Self {
            open_time,
            interpolated: 0.0,
            open: number()?,
            high: number()?,
            low: number()?,
            close: number()?,
            volume: number()?,
        })
    }

    // Spot archives switched timestamp units at 2025-01-01 UTC.
    const MICROSECOND_START: u64 = 1_735_689_600_000_000;

    fn micros(&self) -> io::Result<u64> {
        if self.open_time >= Self::MICROSECOND_START {
            Ok(self.open_time)
        } else {
            self.open_time
                .checked_mul(1_000)
                .ok_or_else(|| io::Error::other("timestamp overflow"))
        }
    }

    fn encode(&self) -> io::Result<Vec<u8>> {
        let mut bytes = serde_json::to_vec(self).map_err(io::Error::other)?;
        bytes.push(b'\n');
        Ok(bytes)
    }
}

/// Calculate the five gains from later/former, keeping the former timestamp.
fn gain_row(former: &KlineJson, later: &KlineJson) -> io::Result<Vec<u8>> {
    #[derive(Serialize)]
    #[serde(crate = "rocket::serde")]
    struct GainRow {
        open_time: u64,
        interpolated: f64,
        open: Option<f64>,
        high: Option<f64>,
        low: Option<f64>,
        close: Option<f64>,
        volume: Option<f64>,
    }
    let calculate = |former: &serde_json::Number, later: &serde_json::Number| {
        gain::gain(former.as_f64()?, later.as_f64()?)
    };
    let row = GainRow {
        open_time: former.open_time,
        interpolated: former.interpolated,
        open: calculate(&former.open, &later.open),
        high: calculate(&former.high, &later.high),
        low: calculate(&former.low, &later.low),
        close: calculate(&former.close, &later.close),
        volume: calculate(&former.volume, &later.volume),
    };
    let mut bytes = serde_json::to_vec(&row).map_err(io::Error::other)?;
    bytes.push(b'\n');
    Ok(bytes)
}

// Propagate publisher failures as body read errors if streaming has begun.
pub(crate) struct KlineReader {
    remaining: u64,
    format: OutputFormat,
    previous: Option<KlineJson>,
    next: Option<KlineJson>,
    receiver: mpsc::Receiver<String>,
    publisher: Option<JoinHandle<anyhow::Result<u64>>>,
    pending: io::Cursor<Vec<u8>>,
}

impl KlineReader {
    pub(crate) fn new(
        remaining: u64,
        format: OutputFormat,
        receiver: mpsc::Receiver<String>,
        publisher: Option<JoinHandle<anyhow::Result<u64>>>,
    ) -> Self {
        Self {
            remaining,
            format,
            previous: None,
            next: None,
            receiver,
            publisher,
            pending: io::Cursor::new(Vec::new()),
        }
    }

    fn set_output(&mut self, bytes: Vec<u8>) {
        if !bytes.is_empty() {
            self.remaining -= 1;
        }
        self.pending = io::Cursor::new(bytes);
    }

    pub(crate) fn set_line(&mut self, line: String) -> io::Result<()> {
        match self.format {
            OutputFormat::Csv => self.set_output(format!("{line}\n").into_bytes()),
            OutputFormat::Jsonl { .. } => self.set_record(KlineJson::parse(&line)?)?,
        }
        Ok(())
    }

    fn set_record(&mut self, record: KlineJson) -> io::Result<()> {
        let output = if matches!(
            self.format,
            OutputFormat::Jsonl {
                carry_forward: true,
                ..
            }
        ) {
            if let Some(previous) = &self.previous {
                let next_time = previous
                    .micros()?
                    .checked_add(60_000_000)
                    .ok_or_else(|| io::Error::other("timestamp overflow"))?;
                if next_time < record.micros()? {
                    let mut filled = previous.clone();
                    filled.interpolated = 1.0;
                    filled.open_time = if next_time >= KlineJson::MICROSECOND_START {
                        next_time
                    } else {
                        next_time / 1_000
                    };
                    self.next = Some(record);
                    filled
                } else {
                    record
                }
            } else {
                record
            }
        } else {
            record
        };
        let bytes = if matches!(self.format, OutputFormat::Jsonl { gain: true, .. }) {
            match &self.previous {
                Some(former) => gain_row(former, &output)?,
                None => Vec::new(),
            }
        } else {
            output.encode()?
        };
        self.set_output(bytes);
        self.previous = Some(output);
        Ok(())
    }
}

impl AsyncRead for KlineReader {
    fn poll_read(
        mut self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        buf: &mut ReadBuf<'_>,
    ) -> Poll<io::Result<()>> {
        if buf.remaining() == 0 {
            return Poll::Ready(Ok(()));
        }
        loop {
            let before = buf.filled().len();
            std::task::ready!(Pin::new(&mut self.pending).poll_read(cx, buf))?;
            if buf.filled().len() > before {
                return Poll::Ready(Ok(()));
            }
            if self.remaining == 0 {
                self.receiver.close();
                if let Some(task) = self.publisher.take() {
                    task.abort();
                }
                self.next = None;
                return Poll::Ready(Ok(()));
            }
            if let Some(next) = self.next.take() {
                self.set_record(next)?;
                continue;
            }
            match self.receiver.poll_recv(cx) {
                Poll::Pending => return Poll::Pending,
                Poll::Ready(Some(line)) => {
                    self.set_line(line)?;
                }
                Poll::Ready(None) => {
                    let Some(task) = self.publisher.as_mut() else {
                        return Poll::Ready(Ok(()));
                    };
                    let result = std::task::ready!(Pin::new(task).poll(cx));
                    self.publisher = None;
                    return Poll::Ready(match result {
                        Ok(Ok(_)) => Ok(()),
                        Ok(Err(error)) => Err(io::Error::other(format!("{error:#}"))),
                        Err(error) => Err(io::Error::other(error)),
                    });
                }
            }
        }
    }
}
