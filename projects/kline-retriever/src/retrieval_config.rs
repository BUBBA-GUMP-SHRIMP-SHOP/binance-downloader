use anyhow::{Context, Result, anyhow, ensure};
use chrono::{DateTime, Duration, TimeZone, Utc};
use serde::{Deserialize, Deserializer, Serialize};
use std::{ops::ControlFlow, path::Path};

const MAX_CLUSTERS: u64 = 50_000;

fn deserialize_window<'de, D>(deserializer: D) -> Result<u64, D::Error>
where
    D: Deserializer<'de>,
{
    let window = u64::deserialize(deserializer)?;
    if window == 0 {
        return Err(serde::de::Error::custom("window must be greater than 0"));
    }
    Ok(window)
}

fn deserialize_clusters<'de, D>(deserializer: D) -> Result<u64, D::Error>
where
    D: Deserializer<'de>,
{
    let clusters = u64::deserialize(deserializer)?;
    if clusters == 0 {
        return Err(serde::de::Error::custom("clusters must be greater than 0"));
    }
    if clusters > MAX_CLUSTERS {
        return Err(serde::de::Error::custom("clusters must not exceed 50000"));
    }
    Ok(clusters)
}

fn default_clusters() -> u64 {
    1
}

fn default_window() -> u64 {
    1
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RetrievalConfig {
    #[serde(default = "Utc::now")]
    pub date: DateTime<Utc>,
    #[serde(default)]
    pub symbol: String,
    #[serde(default = "default_window", deserialize_with = "deserialize_window")]
    pub window: u64,
    #[serde(
        default = "default_clusters",
        deserialize_with = "deserialize_clusters"
    )]
    pub clusters: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub enum RetrievalDateResult {
    Match(DateTime<Utc>),
    Corrected(DateTime<Utc>),
    None,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct RetrievalConfigMeta {
    pub meta: bool,
    pub start_date: DateTime<Utc>,
    pub window: u64,
    pub clusters: u64,
    pub corrected_start_date: RetrievalDateResult,
    pub end_date: Option<DateTime<Utc>>,
}

impl RetrievalConfigMeta {
    pub fn from_config(config: &RetrievalConfig, archive_root: &Path) -> Result<Self> {
        let (count, _) = config.requested_range()?;
        let corrected_start_date =
            resolve_corrected_start_date(archive_root, &config.symbol, config.date)?;
        let end_date = match corrected_start_date {
            RetrievalDateResult::Match(date) | RetrievalDateResult::Corrected(date) => {
                Some(calculate_end_date(date, count)?)
            }
            RetrievalDateResult::None => None,
        };
        Ok(Self {
            meta: true,
            start_date: config.date,
            window: config.window,
            clusters: config.clusters,
            corrected_start_date,
            end_date,
        })
    }
}

impl RetrievalConfig {
    /// Validate the request and return the output limit and requested lower bound.
    pub fn requested_range(&self) -> Result<(u64, DateTime<Utc>)> {
        ensure!(archive::valid_symbol(&self.symbol), "invalid symbol");
        ensure!(self.window > 0, "window must be greater than 0");
        ensure!(
            (1..=MAX_CLUSTERS).contains(&self.clusters),
            "clusters must be between 1 and {MAX_CLUSTERS}"
        );
        let count = self
            .window
            .checked_mul(self.clusters)
            .context("window times clusters exceeds the supported line count")?;
        Ok((count, calculate_end_date(self.date, count)?))
    }
}

fn calculate_end_date(start_date: DateTime<Utc>, count: u64) -> Result<DateTime<Utc>> {
    let duration = i64::try_from(count)
        .ok()
        .and_then(Duration::try_minutes)
        .context("window times clusters exceeds the supported date range")?;
    start_date
        .checked_sub_signed(duration)
        .context("window times clusters exceeds the supported date range")
}

fn resolve_corrected_start_date(
    archive_root: &Path,
    symbol: &str,
    requested_start_date: DateTime<Utc>,
) -> Result<RetrievalDateResult> {
    let requested_start_us = i128::from(requested_start_date.timestamp_micros());
    let mut best: Option<i128> = None;
    let first = archive::MonthlyArchive::new(2017, 1).expect("January is a valid month");
    for month in first
        .through(crate::archive_month(requested_start_date))
        .rev()
    {
        let result = crate::monthly::visit_rows(archive_root, symbol, month, |_, timestamp| {
            if timestamp <= requested_start_us {
                best = best.max(Some(timestamp));
                if timestamp == requested_start_us {
                    return ControlFlow::Break(());
                }
            }
            ControlFlow::Continue(())
        })?;
        // Once this month's rows provide a candidate within the month,
        // older monthly archives cannot contain a newer opening time.
        if result.is_break() {
            break;
        }
        if let Some(timestamp) = best
            && crate::archive_month(timestamp_micros_to_utc(timestamp)?) >= month
        {
            break;
        }
    }
    let Some(best) = best else {
        return Ok(RetrievalDateResult::None);
    };
    let corrected = timestamp_micros_to_utc(best)?;
    if corrected == requested_start_date {
        Ok(RetrievalDateResult::Match(corrected))
    } else {
        Ok(RetrievalDateResult::Corrected(corrected))
    }
}

fn timestamp_micros_to_utc(timestamp_micros: i128) -> Result<DateTime<Utc>> {
    let micros = i64::try_from(timestamp_micros).context("timestamp out of range")?;
    Utc.timestamp_micros(micros)
        .single()
        .ok_or_else(|| anyhow!("timestamp out of range"))
}

impl Default for RetrievalConfig {
    fn default() -> Self {
        Self {
            date: Utc::now(),
            symbol: String::new(),
            window: default_window(),
            clusters: default_clusters(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{RetrievalConfig, RetrievalConfigMeta, RetrievalDateResult};
    use chrono::{DateTime, Utc};
    use std::{
        fs::{self, File},
        io::Write,
        path::Path,
    };

    fn date(value: &str) -> DateTime<Utc> {
        DateTime::parse_from_rfc3339(value)
            .unwrap()
            .with_timezone(&Utc)
    }

    fn row(value: &str) -> String {
        format!("{},1,2,3,4,5", date(value).timestamp_micros())
    }

    fn write_zip(root: &Path, month: &str, body: &str) {
        let name = format!("BTCUSDT-1m-{month}");
        let path = archive::monthly_kline_path(root, "BTCUSDT", &format!("{name}.zip"));
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        let mut zip = zip::ZipWriter::new(File::create(path).unwrap());
        zip.start_file(
            format!("{name}.csv"),
            zip::write::SimpleFileOptions::default()
                .compression_method(zip::CompressionMethod::Deflated),
        )
        .unwrap();
        zip.write_all(body.as_bytes()).unwrap();
        zip.finish().unwrap();
    }

    #[test]
    fn defaults_fields_and_round_trips_json() {
        let config = RetrievalConfig::default();

        assert!(config.symbol.is_empty());
        assert_eq!(config.window, 1);
        assert_eq!(config.clusters, 1);

        let json = serde_json::to_string(&config).unwrap();
        let decoded: RetrievalConfig = serde_json::from_str(&json).unwrap();
        assert_eq!(decoded.symbol, config.symbol);
        assert_eq!(decoded.window, config.window);
        assert_eq!(decoded.clusters, config.clusters);
    }

    #[test]
    fn clusters_cannot_exceed_limit() {
        let result = serde_json::from_str::<RetrievalConfig>(
            r#"{"symbol":"BTCUSDT","window":10,"clusters":50001}"#,
        );

        assert!(result.is_err());
    }

    #[test]
    fn window_and_clusters_must_be_positive() {
        let zero_window =
            serde_json::from_str::<RetrievalConfig>(r#"{"symbol":"BTCUSDT","window":0}"#);
        let zero_clusters = serde_json::from_str::<RetrievalConfig>(
            r#"{"symbol":"BTCUSDT","window":10,"clusters":0}"#,
        );

        assert!(zero_window.is_err());
        assert!(zero_clusters.is_err());
    }

    #[test]
    fn meta_marks_match_and_computes_end_date_from_corrected_start_date() {
        let root = tempfile::tempdir().unwrap();
        write_zip(
            root.path(),
            "2026-01",
            &format!(
                "{}\n{}",
                row("2026-01-02T09:59:00Z"),
                row("2026-01-02T10:00:00Z")
            ),
        );
        let config = RetrievalConfig {
            date: date("2026-01-02T10:00:00Z"),
            symbol: "BTCUSDT".into(),
            window: 10,
            clusters: 3,
        };

        let meta = RetrievalConfigMeta::from_config(&config, root.path()).unwrap();

        assert_eq!(
            meta.corrected_start_date,
            RetrievalDateResult::Match(date("2026-01-02T10:00:00Z"))
        );
        assert_eq!(meta.end_date, Some(date("2026-01-02T09:30:00Z")));
    }

    #[test]
    fn meta_marks_corrected_when_only_earlier_data_row_exists() {
        let root = tempfile::tempdir().unwrap();
        write_zip(root.path(), "2026-01", &row("2026-01-02T10:00:00Z"));
        let config = RetrievalConfig {
            date: date("2026-01-02T10:01:00Z"),
            symbol: "BTCUSDT".into(),
            window: 10,
            clusters: 2,
        };

        let meta = RetrievalConfigMeta::from_config(&config, root.path()).unwrap();

        assert_eq!(
            meta.corrected_start_date,
            RetrievalDateResult::Corrected(date("2026-01-02T10:00:00Z"))
        );
        assert_eq!(meta.end_date, Some(date("2026-01-02T09:40:00Z")));
    }

    #[test]
    fn meta_marks_none_when_no_past_data_row_exists() {
        let root = tempfile::tempdir().unwrap();
        write_zip(root.path(), "2026-01", &row("2026-01-02T10:02:00Z"));
        let config = RetrievalConfig {
            date: date("2026-01-02T10:01:00Z"),
            symbol: "BTCUSDT".into(),
            window: 10,
            clusters: 2,
        };

        let meta = RetrievalConfigMeta::from_config(&config, root.path()).unwrap();

        assert_eq!(meta.corrected_start_date, RetrievalDateResult::None);
        assert_eq!(meta.end_date, None);
    }
}
