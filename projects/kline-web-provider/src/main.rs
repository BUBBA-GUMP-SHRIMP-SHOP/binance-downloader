mod gain;
mod rapido;
mod streaming;

use binance_downloader::{DownloadArgs, DownloadOptions};
use chrono::{DateTime, Datelike, Utc};
use clap::Parser;
use kline_retriever::{
    publish_lines_bounded,
    retrieval_config::{RetrievalConfig, RetrievalConfigMeta, RetrievalDateResult},
};
use rocket::serde::json::Json;
use rocket::tokio::{
    self,
    io::{AsyncRead, AsyncReadExt},
    sync::mpsc,
};
use rocket::{Build, Rocket, State, get, launch, routes};
use rocket::{
    http::{ContentType, Status},
    response::{status, stream::ReaderStream},
};
use std::{io::Cursor, path::PathBuf, sync::Arc};
use streaming::{KlineReader, OutputFormat};

#[derive(Parser)]
#[command(about = "Serve Binance monthly 1-minute spot klines")]
struct Args {
    #[command(flatten)]
    download: DownloadArgs,
}

struct ArchiveRoot {
    path: PathBuf,
    download_gate: Arc<tokio::sync::Mutex<()>>,
    download_options: DownloadOptions,
}

async fn ensure_downloaded(
    options: DownloadOptions,
    symbol: &str,
    start: DateTime<Utc>,
    end: DateTime<Utc>,
    required: bool,
) -> anyhow::Result<()> {
    let (sender, downloads) = if required {
        binance_downloader::start_required_downloads(options, 100)?
    } else {
        binance_downloader::start_downloads(options, 100)?
    };
    let month = |date: DateTime<Utc>| {
        archive::MonthlyArchive::new(date.year(), date.month()).expect("chrono month is valid")
    };
    let queued = async {
        for month in month(start).through(month(end)) {
            let stem = month.stem(symbol);
            sender
                .add_link(format!(
                    "https://data.binance.vision/data/spot/monthly/klines/{symbol}/1m/{stem}.zip"
                ))
                .await?;
        }
        anyhow::Ok(())
    }
    .await;
    drop(sender);
    let completed = downloads.await?;
    queued?;
    completed
}

type ApiError = status::Custom<String>;

fn invalid(message: impl ToString) -> ApiError {
    status::Custom(Status::UnprocessableEntity, message.to_string())
}

fn archive_error(error: impl std::fmt::Display) -> ApiError {
    eprintln!("Archive retrieval failed: {error}");
    status::Custom(
        Status::InternalServerError,
        "Archive retrieval failed".into(),
    )
}

#[derive(rocket::FromForm)]
struct MetaOptions {
    #[field(name = "includeConfigMeta")]
    include_config_meta: Option<bool>,
}

#[rocket::post("/klines?<options..>", format = "json", data = "<config>")]
async fn klines(
    options: MetaOptions,
    config: Json<RetrievalConfig>,
    root: &State<ArchiveRoot>,
) -> Result<(ContentType, ReaderStream![impl AsyncRead]), ApiError> {
    let (prefix, reader) = start_stream(
        config.into_inner(),
        root,
        OutputFormat::Csv,
        false,
        options.include_config_meta.unwrap_or(false),
    )
    .await?;
    Ok((
        ContentType::new("text", "csv"),
        ReaderStream::one(prefix.chain(reader)),
    ))
}

#[derive(rocket::FromForm)]
struct JsonlOptions {
    #[field(name = "includeConfigMeta")]
    include_config_meta: Option<bool>,
    #[field(name = "carry-forward")]
    carry_forward: Option<bool>,
    gain: Option<bool>,
}

#[rocket::post("/klines-jsonl?<options..>", format = "json", data = "<config>")]
async fn klines_jsonl(
    options: JsonlOptions,
    config: Json<RetrievalConfig>,
    root: &State<ArchiveRoot>,
) -> Result<(ContentType, ReaderStream![impl AsyncRead]), ApiError> {
    let (prefix, reader) = start_stream(
        config.into_inner(),
        root,
        OutputFormat::Jsonl {
            carry_forward: options.carry_forward.unwrap_or(false),
            gain: options.gain.unwrap_or(false),
        },
        false,
        options.include_config_meta.unwrap_or(false),
    )
    .await?;
    Ok((
        ContentType::new("application", "x-ndjson"),
        ReaderStream::one(prefix.chain(reader)),
    ))
}

#[rocket::post("/indi-jsonl?<options..>", format = "json", data = "<config>")]
async fn indi_jsonl(
    options: MetaOptions,
    config: Json<RetrievalConfig>,
    root: &State<ArchiveRoot>,
) -> Result<(ContentType, ReaderStream![impl AsyncRead]), ApiError> {
    let config = config.into_inner();
    let window = config.window;
    let (prefix, reader) = start_stream(
        config,
        root,
        OutputFormat::Jsonl {
            carry_forward: true,
            gain: true,
        },
        true,
        options.include_config_meta.unwrap_or(false),
    )
    .await?;
    Ok((
        ContentType::new("application", "x-ndjson"),
        ReaderStream::one(prefix.chain(rapido::Reader::new(reader, window))),
    ))
}

async fn prepare_downloads(
    root: &ArchiveRoot,
    symbol: &str,
    start: DateTime<Utc>,
    end: DateTime<Utc>,
    require_downloads: bool,
) -> Result<(), ApiError> {
    // Keep the gate until downloads finish even if this request disconnects.
    let download_options = root.download_options.clone();
    let download_symbol = symbol.to_owned();
    let gate = root.download_gate.clone();
    // Finish preparation before creating a publisher or reading any rows.
    let preparation = tokio::spawn(async move {
        let _guard = gate.lock().await;
        ensure_downloaded(
            download_options,
            &download_symbol,
            start,
            end,
            require_downloads,
        )
        .await
    })
    .await;
    let result = preparation.map_err(archive_error)?;
    if require_downloads {
        result.map_err(|error| {
            eprintln!("Required archive download failed: {error:#}");
            status::Custom(
                Status::ServiceUnavailable,
                "Required archive download failed".into(),
            )
        })?;
    }
    Ok(())
}

async fn start_stream(
    config: RetrievalConfig,
    root: &ArchiveRoot,
    format: OutputFormat,
    require_downloads: bool,
    include_config_meta: bool,
) -> Result<(Cursor<Vec<u8>>, KlineReader), ApiError> {
    let (remaining, requested_end) = config.requested_range().map_err(invalid)?;
    let requested_start = config.date;

    prepare_downloads(
        root,
        &config.symbol,
        requested_end,
        requested_start,
        require_downloads,
    )
    .await?;
    let archive_path = root.path.clone();
    let meta_config = config.clone();
    let meta = tokio::task::spawn_blocking(move || {
        RetrievalConfigMeta::from_config(&meta_config, &archive_path)
    })
    .await
    .map_err(archive_error)?
    .map_err(archive_error)?;

    // Correction can extend the lower bound into months outside the initial span.
    if let Some(end_date) = meta.end_date
        && (end_date.year(), end_date.month()) < (requested_end.year(), requested_end.month())
    {
        let last_unprepared_day = requested_end
            .date_naive()
            .with_day(1)
            .and_then(|date| date.pred_opt())
            .and_then(|date| date.and_hms_opt(0, 0, 0))
            .ok_or_else(|| invalid("archive month is out of range"))?
            .and_utc();
        prepare_downloads(
            root,
            &config.symbol,
            end_date,
            last_unprepared_day,
            require_downloads,
        )
        .await?;
    }

    let (sender, mut receiver) = mpsc::channel(64);
    let (first, publisher) = match (meta.corrected_start_date.clone(), meta.end_date) {
        (RetrievalDateResult::Match(corrected_start), Some(end_date))
        | (RetrievalDateResult::Corrected(corrected_start), Some(end_date)) => {
            let publisher = tokio::spawn(publish_lines_bounded(
                root.path.clone(),
                config.symbol.clone(),
                end_date,
                corrected_start,
                sender,
            ));
            // Detect failures before the first matching row before sending HTTP headers.
            let first = receiver.recv().await;
            let publisher = if first.is_none() {
                publisher
                    .await
                    .map_err(archive_error)?
                    .map_err(archive_error)?;
                None
            } else {
                Some(publisher)
            };
            (first, publisher)
        }
        _ => (None, None),
    };

    let mut reader = KlineReader::new(remaining, format, receiver, publisher);
    if let Some(line) = first {
        reader.set_line(line).map_err(archive_error)?;
    }
    let mut prefix = Vec::new();
    if include_config_meta {
        serde_json::to_writer(&mut prefix, &meta).map_err(archive_error)?;
        prefix.push(b'\n');
    }
    Ok((Cursor::new(prefix), reader))
}

#[get("/")]
fn index() -> &'static str {
    "kline-web-provider"
}

#[get("/health")]
fn health() -> &'static str {
    "ok"
}

#[launch]
fn rocket() -> Rocket<Build> {
    build_rocket_with_options(Args::parse().download.into())
}

#[cfg(test)]
fn build_rocket(root: PathBuf) -> Rocket<Build> {
    build_rocket_with_options(DownloadOptions {
        destination: Some(root),
        quiet: true,
        ..Default::default()
    })
}

fn build_rocket_with_options(mut options: DownloadOptions) -> Rocket<Build> {
    let root = options
        .destination
        .clone()
        .unwrap_or_else(archive::default_archive_root);
    options.destination = Some(root.clone());
    rocket::build()
        .manage(ArchiveRoot {
            path: root,
            download_gate: Arc::new(tokio::sync::Mutex::new(())),
            download_options: options,
        })
        .mount(
            "/",
            routes![index, health, klines, klines_jsonl, indi_jsonl],
        )
}

#[cfg(test)]
mod tests;
