use anyhow::{Context, ensure};
use binance::{
    api::Binance,
    market::Market,
    model::{KlineSummaries, KlineSummary},
};
use serde::{Deserialize, Serialize};
use std::sync::LazyLock;

const MAX_KLINES: u16 = 1_000;
static MARKET: LazyLock<Market> = LazyLock::new(|| Binance::new(None, None));

#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct Ohlc {
    pub open_time: u64,
    pub open: f64,
    pub high: f64,
    pub low: f64,
    pub close: f64,
}

fn parse_price(value: &str) -> anyhow::Result<f64> {
    let price = value.parse::<f64>()?;
    ensure!(price.is_finite() && price > 0.0, "invalid price {value}");
    Ok(price)
}

impl TryFrom<KlineSummary> for Ohlc {
    type Error = anyhow::Error;

    fn try_from(kline: KlineSummary) -> anyhow::Result<Self> {
        Ok(Self {
            open_time: kline.open_time.try_into()?,
            open: parse_price(&kline.open)?,
            high: parse_price(&kline.high)?,
            low: parse_price(&kline.low)?,
            close: parse_price(&kline.close)?,
        })
    }
}

pub struct Snapshot {
    pub candles: Vec<Ohlc>,
    pub price: f64,
}

/// Return newest-first groups of symmetric one-minute GAIN percentages.
/// Each field compares to its previous value, then the latest close gain
/// is subtracted in percentage points. The newest candle may still be forming.
pub fn query_binance_ohlc(
    symbol: &str,
    groups: usize,
    minutes_per_group: usize,
) -> anyhow::Result<Snapshot> {
    let limit = query_limit(groups, minutes_per_group)?;
    let candles = fetch_candles(symbol, limit)?;
    Ok(Snapshot {
        price: candles.last().context("missing latest price")?.close,
        candles: aggregate(&candles, minutes_per_group)?,
    })
}

// Include the current group at index zero in addition to the requested history.
pub(super) fn query_limit(groups: usize, minutes_per_group: usize) -> anyhow::Result<u16> {
    ensure!(groups > 0, "groups must be positive");
    request_limit(
        groups.checked_add(1).context("group count overflowed")?,
        minutes_per_group,
    )
}

fn request_limit(groups: usize, minutes_per_group: usize) -> anyhow::Result<u16> {
    // One extra candle supplies the baseline for the first return.
    let returns = groups
        .checked_mul(minutes_per_group)
        .context("requested candle count overflowed")?;
    ensure!(
        (1..usize::from(MAX_KLINES)).contains(&returns),
        "groups × minutes per group must be between 1 and {}",
        MAX_KLINES - 1
    );
    Ok(u16::try_from(returns + 1)?)
}

fn fetch_candles(symbol: &str, limit: u16) -> anyhow::Result<Vec<Ohlc>> {
    let KlineSummaries::AllKlineSummaries(klines) = MARKET
        .get_klines(symbol, "1m", limit, None, None)
        .map_err(|e| anyhow::anyhow!("Failed to fetch klines for {symbol}: {e}"))?;
    let limit = usize::from(limit);
    ensure!(
        klines.len() == limit,
        "expected {limit} candles for {symbol}, received {}",
        klines.len()
    );
    let mut candles = Vec::with_capacity(limit);
    for kline in klines {
        let timestamp = kline.open_time;
        candles.push(
            Ohlc::try_from(kline)
                .with_context(|| format!("invalid {symbol} candle at {timestamp}"))?,
        );
    }
    Ok(candles)
}

fn gain(former: f64, later: f64) -> anyhow::Result<f64> {
    kline_gain::gain(former, later).context("undefined OHLC gain")
}

/// Expects one baseline candle followed by complete groups of positive width.
fn aggregate(candles: &[Ohlc], width: usize) -> anyhow::Result<Vec<Ohlc>> {
    let [.., previous, last] = candles else {
        return Ok(Vec::new());
    };
    let latest_close_gain = gain(previous.close, last.close)?;
    // Adjacent groups share one candle as the next group's baseline.
    candles
        .windows(width + 1)
        .step_by(width)
        .rev()
        .map(|group| group_gains(group, latest_close_gain))
        .collect()
}

/// Recover the five decimal places from kline-gain before truncating toward
/// zero, so subtraction noise cannot turn e.g. 0.0001 into 0.000099999...
fn centered_gain(value: f64, latest_close_gain: f64) -> f64 {
    let units = ((value - latest_close_gain) * 100_000.0).round();
    let truncated = (units / 10.0).trunc();
    if truncated == 0.0 {
        0.0
    } else {
        truncated / 10_000.0
    }
}

fn group_gains(group: &[Ohlc], latest_close_gain: f64) -> anyhow::Result<Ohlc> {
    let baseline = &group[0];
    let first = &group[1];
    let last = &group[group.len() - 1];
    let penultimate = &group[group.len() - 2];

    // High and low track changes against the same field of the prior minute.
    let mut high = f64::MIN;
    let mut low = f64::MAX;
    for [previous, current] in group.array_windows() {
        high = high.max(gain(previous.high, current.high)?);
        low = low.min(gain(previous.low, current.low)?);
    }
    Ok(Ohlc {
        open_time: first.open_time,
        open: centered_gain(gain(baseline.open, first.open)?, latest_close_gain),
        high: centered_gain(high, latest_close_gain),
        low: centered_gain(low, latest_close_gain),
        close: centered_gain(gain(penultimate.close, last.close)?, latest_close_gain),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn truncates_centered_gains_to_four_decimal_places() {
        assert_eq!(centered_gain(1.23459, 0.1), 1.1345);
        assert_eq!(centered_gain(0.1, 1.23459), -1.1345);
        assert_eq!(centered_gain(0.3, 0.2), 0.1);
        assert_eq!(centered_gain(0.0, 0.00009).to_bits(), 0);
    }

    #[test]
    fn returns_newest_group_first_and_centers_on_latest_close() {
        let candles = [4., 8., 4., 8., 10.]
            .into_iter()
            .enumerate()
            .map(|(i, p)| Ohlc {
                open_time: i as u64 * 60_000,
                open: p,
                high: p,
                low: p,
                close: p,
            })
            .collect::<Vec<_>>();
        let result = aggregate(&candles, 2).unwrap();
        assert_eq!(result.len(), 2);
        let older = &result[1];
        assert_eq!(older.open_time, 60000);
        assert_eq!(
            (older.open, older.high, older.low, older.close),
            (75., 75., -125., -125.)
        );
        assert_eq!(result[0].open_time, 180000);
        assert_eq!(result[0].close, 0.);
    }

    #[test]
    fn single_minute_group_uses_field_specific_baselines() {
        let candles = [
            Ohlc {
                open_time: 0,
                open: 6.,
                high: 16.,
                low: 4.,
                close: 8.,
            },
            Ohlc {
                open_time: 60000,
                open: 12.,
                high: 20.,
                low: 2.,
                close: 10.,
            },
        ];
        let result = aggregate(&candles, 1).unwrap();
        let candle = &result[0];
        assert_eq!(
            (candle.open, candle.high, candle.low, candle.close),
            (75., 0., -125., 0.)
        );
    }

    #[test]
    fn request_includes_one_baseline_and_respects_limit() {
        assert_eq!(request_limit(10, 5).unwrap(), 51);
        assert_eq!(request_limit(3, 333).unwrap(), 1000);
        for (n, w) in [(0, 1), (1, 0), (1000, 1), (usize::MAX, 2)] {
            assert!(request_limit(n, w).is_err());
        }
    }

    #[test]
    fn rejects_invalid_prices() {
        for value in ["bad", "0", "-1", "NaN", "inf"] {
            assert!(parse_price(value).is_err());
        }
    }
}
