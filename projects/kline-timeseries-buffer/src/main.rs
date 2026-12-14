mod ohlc;

use rocket::{
    http::{ContentType, Status},
    serde::json::serde_json,
    tokio::task,
};

#[derive(rocket::FromForm, Default)]
struct Columns {
    meta: bool,
    low: bool,
    high: bool,
    close: bool,
    open: bool,
}

impl Columns {
    fn values(&self, candle: &ohlc::Ohlc) -> impl Iterator<Item = (&'static str, f64)> {
        [
            (self.low, "low", candle.low),
            (self.high, "high", candle.high),
            (self.close, "close", candle.close),
            (self.open, "open", candle.open),
        ]
        .into_iter()
        .filter_map(|(enabled, name, value)| enabled.then_some((name, value)))
    }

    fn selected(&self) -> bool {
        self.low || self.high || self.close || self.open
    }
}

#[rocket::get("/query_binance_ohlc?<symbol>&<groups>&<minutes_per_group>&<columns..>")]
async fn query_binance_ohlc(
    symbol: Option<&str>,
    groups: Option<usize>,
    minutes_per_group: Option<usize>,
    columns: Columns,
) -> Result<(ContentType, Vec<u8>), Status> {
    let symbol = symbol.unwrap_or("BTCUSDT").trim().to_uppercase();
    let groups = groups.unwrap_or(10);
    let minutes_per_group = minutes_per_group.unwrap_or(5);
    if symbol.is_empty() || ohlc::query_limit(groups, minutes_per_group).is_err() {
        return Err(Status::BadRequest);
    }

    // The Binance client performs blocking HTTP requests.
    let snapshot =
        task::spawn_blocking(move || ohlc::query_binance_ohlc(&symbol, groups, minutes_per_group))
            .await
            .map_err(|_| Status::InternalServerError)?
            .map_err(|error| {
                eprintln!("OHLC query failed: {error:#}");
                Status::BadGateway
            })?;
    let body = jsonl(
        &snapshot.candles,
        &columns,
        groups,
        minutes_per_group,
        snapshot.price,
    )
    .map_err(|_| Status::InternalServerError)?;
    Ok((ContentType::new("application", "x-ndjson"), body))
}

fn jsonl(
    candles: &[ohlc::Ohlc],
    columns: &Columns,
    groups: usize,
    minutes_per_group: usize,
    price: f64,
) -> serde_json::Result<Vec<u8>> {
    let mut body = Vec::new();
    if columns.meta {
        #[derive(serde::Serialize)]
        struct Metadata {
            meta: bool,
            price: f64,
            series: Vec<(u64, f64)>,
            groups: usize,
            minutes_per_group: usize,
        }
        let metadata = Metadata {
            meta: true,
            price,
            series: candles
                .iter()
                // Match the first indexed field, or use close for full candles.
                .map(|c| {
                    (
                        c.open_time,
                        columns.values(c).next().map_or(c.close, |(_, value)| value),
                    )
                })
                .collect(),
            groups,
            minutes_per_group,
        };
        serde_json::to_writer(&mut body, &metadata)?;
        body.push(b'\n');
    }
    if columns.selected() {
        // One row per query, indexed from the newest group.
        use serde::ser::{SerializeMap, Serializer};
        let mut serializer = serde_json::Serializer::new(&mut body);
        let mut row = serializer.serialize_map(None)?;
        for (index, candle) in candles.iter().enumerate() {
            for (name, value) in columns.values(candle) {
                row.serialize_entry(&format!("{name}_{index}"), &value)?;
            }
        }
        row.end()?;
        body.push(b'\n');
        return Ok(body);
    }

    for candle in candles {
        serde_json::to_writer(&mut body, candle)?;
        body.push(b'\n');
    }
    Ok(body)
}

#[rocket::launch]
fn rocket() -> _ {
    rocket::custom(rocket::Config::figment().merge(("port", 8000_u16)))
        .mount("/", rocket::routes![query_binance_ohlc])
}

#[cfg(test)]
mod tests {
    use super::*;
    use rocket::local::blocking::Client;

    #[test]
    fn jsonl_preserves_order_and_terminates_each_object() {
        let candles = [600000, 300000].map(|open_time| ohlc::Ohlc {
            open_time,
            open: 1.,
            high: 2.,
            low: -1.,
            close: 0.,
        });
        let body =
            String::from_utf8(jsonl(&candles, &Columns::default(), 1, 5, 123.45).unwrap()).unwrap();
        assert!(body.ends_with('\n'));
        let timestamps: Vec<_> = body
            .lines()
            .map(|line| serde_json::from_str::<ohlc::Ohlc>(line).unwrap().open_time)
            .collect();
        assert_eq!(timestamps, [600000, 300000]);
    }

    #[test]
    fn metadata_matches_first_selected_gain_or_defaults_to_close() {
        let candles = [600000, 300000].map(|open_time| ohlc::Ohlc {
            open_time,
            open: 1.,
            high: 2.,
            low: -1.,
            close: 0.,
        });
        for (columns, expected) in [
            (
                Columns {
                    meta: true,
                    ..Default::default()
                },
                0.,
            ),
            (
                Columns {
                    meta: true,
                    low: true,
                    high: true,
                    ..Default::default()
                },
                -1.,
            ),
            (
                Columns {
                    meta: true,
                    high: true,
                    ..Default::default()
                },
                2.,
            ),
            (
                Columns {
                    meta: true,
                    open: true,
                    ..Default::default()
                },
                1.,
            ),
        ] {
            let body = String::from_utf8(jsonl(&candles, &columns, 1, 5, 123.45).unwrap()).unwrap();
            let (header, data) = body.split_once('\n').unwrap();
            assert_eq!(
                serde_json::from_str::<serde_json::Value>(header).unwrap(),
                serde_json::json!({"meta":true,"price":123.45,"series":[[600000,expected],[300000,expected]],"groups":1,"minutes_per_group":5})
            );
            let plain = Columns {
                meta: false,
                ..columns
            };
            assert_eq!(
                data.as_bytes(),
                jsonl(&candles, &plain, 1, 5, 123.45).unwrap()
            );
        }
    }

    #[test]
    fn selected_columns_share_one_newest_first_row() {
        let candles = [1., 2., 3.].map(|n| ohlc::Ohlc {
            open_time: 0,
            open: n,
            high: n + 1.,
            low: -n,
            close: n,
        });
        let columns = Columns {
            low: true,
            close: true,
            ..Default::default()
        };
        let body = jsonl(&candles, &columns, 2, 5, 123.45).unwrap();
        assert_eq!(body.last(), Some(&b'\n'));
        assert_eq!(
            serde_json::from_slice::<serde_json::Value>(&body).unwrap(),
            serde_json::json!({"low_0":-1.0,"low_1":-2.0,"low_2":-3.0,
                              "close_0":1.0,"close_1":2.0,"close_2":3.0})
        );
    }

    #[test]
    fn rejects_invalid_queries_before_contacting_binance() {
        let client = Client::tracked(rocket()).unwrap();
        assert_eq!(client.rocket().config().port, 8000);
        for query in [
            "symbol=",
            "groups=0",
            "minutes_per_group=0",
            "groups=200&minutes_per_group=5",
            "groups=199&minutes_per_group=5&low=true",
        ] {
            let response = client
                .get(format!("/query_binance_ohlc?{query}"))
                .dispatch();
            assert_eq!(response.status(), Status::BadRequest, "{query}");
        }
    }
}
