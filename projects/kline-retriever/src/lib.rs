//! Stream locally archived monthly spot klines through a Tokio channel.

mod monthly;
pub mod retrieval_config;

use anyhow::{Context, Result, ensure};
use archive::MonthlyArchive;
pub use chrono::{DateTime, Utc};
use chrono::{Datelike, NaiveDateTime};
use std::{ops::ControlFlow, path::PathBuf};
use tokio::sync::mpsc::{Sender, UnboundedSender};

/// Parse a minute-precision date (`YYYY-MM-DDTHH:MM`), interpreted as UTC.
pub fn parse_date(value: &str) -> Result<DateTime<Utc>> {
    ensure!(value.len() == 16, "expected YYYY-MM-DDTHH:MM");
    NaiveDateTime::parse_from_str(value, "%Y-%m-%dT%H:%M")
        .map(|date| date.and_utc())
        .context("invalid date")
}

/// Publish CSV rows with opening timestamps in the inclusive UTC date range.
/// Monthly ZIPs are processed chronologically, preserving their CSV row order.
/// Missing months are skipped. Files are decompressed on a blocking worker.
/// Returns the number of published rows; dropping the receiver stops reading.
/// The caller must drop other sender clones for the receiver to reach EOF.
pub async fn publish_lines(
    archive_root: PathBuf,
    symbol: String,
    start: DateTime<Utc>,
    end: DateTime<Utc>,
    sender: UnboundedSender<String>,
) -> Result<u64> {
    publish(
        archive_root,
        symbol,
        start,
        end,
        sender,
        UnboundedSender::is_closed,
        |sender, row| sender.send(row).is_ok(),
    )
    .await
}

/// Publish rows with backpressure on a bounded channel.
pub async fn publish_lines_bounded(
    archive_root: PathBuf,
    symbol: String,
    start: DateTime<Utc>,
    end: DateTime<Utc>,
    sender: Sender<String>,
) -> Result<u64> {
    publish(
        archive_root,
        symbol,
        start,
        end,
        sender,
        Sender::is_closed,
        |sender, row| sender.blocking_send(row).is_ok(),
    )
    .await
}

fn archive_month(date: DateTime<Utc>) -> MonthlyArchive {
    MonthlyArchive::new(date.year(), date.month()).expect("chrono month is valid")
}

async fn publish<S: Send + 'static>(
    archive_root: PathBuf,
    symbol: String,
    start: DateTime<Utc>,
    end: DateTime<Utc>,
    sender: S,
    is_closed: impl Fn(&S) -> bool + Send + 'static,
    send: impl Fn(&S, String) -> bool + Send + 'static,
) -> Result<u64> {
    ensure!(start <= end, "start date must not follow end date");
    ensure!(archive::valid_symbol(&symbol), "invalid symbol");
    tokio::task::spawn_blocking(move || {
        let range = i128::from(start.timestamp_micros())..=i128::from(end.timestamp_micros());
        let mut published = 0;
        for month in archive_month(start).through(archive_month(end)) {
            if is_closed(&sender) {
                break;
            }
            let result = monthly::visit_rows(&archive_root, &symbol, month, |line, timestamp| {
                if is_closed(&sender) {
                    return ControlFlow::Break(());
                }
                if range.contains(&timestamp) {
                    if !send(&sender, line) {
                        return ControlFlow::Break(());
                    }
                    published += 1;
                }
                ControlFlow::Continue(())
            })?;
            if result.is_break() {
                break;
            }
        }
        Ok(published)
    })
    .await
    .context("archive reader task failed")?
}
