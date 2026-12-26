use super::build_rocket;
use rocket::{
    http::{ContentType, Status},
    local::blocking::Client,
};

#[test]
fn downloader_arguments_reach_server_state() {
    use clap::Parser;
    let args = super::Args::try_parse_from([
        "kline-web-provider",
        "-d",
        "/tmp/custom-archive",
        "-j",
        "7",
        "--no-progress",
        "-q",
    ])
    .unwrap();
    let server = super::build_rocket_with_options(args.download.into());
    let state = server.state::<super::ArchiveRoot>().unwrap();
    assert_eq!(state.path, std::path::PathBuf::from("/tmp/custom-archive"));
    assert_eq!(
        state.download_options.destination.as_ref(),
        Some(&state.path)
    );
    assert_eq!(state.download_options.jobs, 7);
    assert!(state.download_options.no_progress);
    assert!(state.download_options.quiet);
    for jobs in ["0", "257"] {
        assert!(super::Args::try_parse_from(["provider", "--jobs", jobs]).is_err());
    }
}

fn write_month(root: &std::path::Path, year: i32, month: u8, body: &[u8]) {
    use std::io::Write;
    let name = format!("BTCUSDT-1m-{year:04}-{month:02}");
    let path = archive::monthly_kline_path(root, "BTCUSDT", &format!("{name}.zip"));
    std::fs::create_dir_all(path.parent().unwrap()).unwrap();
    let mut zip = zip::ZipWriter::new(std::fs::File::create(path).unwrap());
    zip.start_file(
        format!("{name}.csv"),
        zip::write::SimpleFileOptions::default(),
    )
    .unwrap();
    zip.write_all(body).unwrap();
    zip.finish().unwrap();
}

fn write_zip(root: &std::path::Path) {
    write_month(
        root,
        2025,
        1,
        b"1735689600000000,1,2,3,4,5\n1735689660000000,6,7,8,9,10\n",
    );
}

#[test]
fn klines_accepts_date_ranges() {
    let root = tempfile::tempdir().unwrap();
    write_month(root.path(), 2024, 12, b"");
    let client = Client::tracked(build_rocket(root.path().into())).unwrap();
    write_zip(root.path());
    let body = r#"{"date":"2025-01-01T00:01:00Z","window":2,"symbol":"BTCUSDT"}"#;
    let response = client
        .post("/klines")
        .header(ContentType::JSON)
        .body(body)
        .dispatch();
    assert_eq!(response.status(), Status::Ok);
    assert_eq!(
        response.content_type(),
        Some(ContentType::new("text", "csv"))
    );
    assert_eq!(
        response.into_string().unwrap(),
        "1735689600000000,1,2,3,4,5\n1735689660000000,6,7,8,9,10\n"
    );
}

#[test]
fn endpoints_default_to_one_output_row_and_correct_the_anchor() {
    let root = tempfile::tempdir().unwrap();
    write_zip(root.path());
    write_month(root.path(), 2025, 2, b"");
    write_month(root.path(), 2024, 12, b"");
    let client = Client::tracked(build_rocket(root.path().into())).unwrap();
    for route in ["/klines", "/klines-jsonl"] {
        let response = client
            .post(format!("{route}?includeConfigMeta=true"))
            .header(ContentType::JSON)
            .body(r#"{"date":"2025-02-01T00:01:00Z","symbol":"BTCUSDT"}"#)
            .dispatch();
        assert_eq!(response.status(), Status::Ok);
        let body = response.into_string().unwrap();
        let mut lines = body.lines();
        let meta: serde_json::Value = serde_json::from_str(lines.next().unwrap()).unwrap();
        assert_eq!(
            meta["correctedStartDate"]["Corrected"],
            "2025-01-01T00:01:00Z"
        );
        assert_eq!(lines.count(), 1);
    }
}

#[test]
fn window_limits_output_lines_within_the_date_range() {
    let root = tempfile::tempdir().unwrap();
    write_month(
        root.path(),
        2025,
        1,
        b"1735689600000000,1,2,3,4,5\n1735689660000000,6,7,8,9,10\n1735689780000000,6,7,8,9,10\n",
    );
    write_month(root.path(), 2024, 12, b"");
    let client = Client::tracked(build_rocket(root.path().into())).unwrap();
    for (route, available, last_minute) in [
        ("/klines", 2, "01"),
        ("/klines-jsonl", 2, "01"),
        ("/klines-jsonl?carry-forward=true", 4, "03"),
        ("/klines-jsonl?gain=true", 1, "01"),
        ("/klines-jsonl?carry-forward=true&gain=true", 3, "03"),
    ] {
        for window in [1, 2, 3, 100] {
            let body = format!(
                r#"{{"date":"2025-01-01T00:{last_minute}:00Z","symbol":"BTCUSDT","window":{window}}}"#
            );
            let response = client
                .post(route)
                .header(ContentType::JSON)
                .body(body)
                .dispatch();
            assert_eq!(response.status(), Status::Ok);
            assert_eq!(
                response.into_string().unwrap().lines().count(),
                if route == "/klines-jsonl?carry-forward=true&gain=true" && window == 1 {
                    // Only the final real row lies in this shortened range.
                    0
                } else {
                    window.min(available)
                }
            );
        }
        for window in ["0", "-1", "1.5", "null", "\"2\""] {
            let body = format!(r#"{{"symbol":"BTCUSDT","window":{window}}}"#);
            assert_eq!(
                client
                    .post(route)
                    .header(ContentType::JSON)
                    .body(body)
                    .dispatch()
                    .status(),
                Status::UnprocessableEntity
            );
        }
    }
}

#[test]
fn ten_line_window_with_three_clusters_returns_thirty_lines() {
    let root = tempfile::tempdir().unwrap();
    let rows: String = (0..=60)
        .map(|minute| {
            format!(
                "{},1,2,3,4,5\n",
                1_735_689_600_000_000u64 + minute * 60_000_000
            )
        })
        .collect();
    write_month(root.path(), 2025, 1, rows.as_bytes());
    write_month(root.path(), 2024, 12, b"");
    let client = Client::tracked(build_rocket(root.path().into())).unwrap();
    for route in [
        "/klines",
        "/klines-jsonl",
        "/klines-jsonl?gain=true",
        "/klines-jsonl?carry-forward=true&gain=true",
    ] {
        let response = client
            .post(route)
            .header(ContentType::JSON)
            .body(r#"{"symbol":"BTCUSDT","date":"2025-01-01T01:00:00Z","window":10,"clusters":3}"#)
            .dispatch();
        assert_eq!(response.status(), Status::Ok);
        let body = response.into_string().unwrap();
        assert_eq!(body.lines().count(), 30);
        // startDate 01:00 minus (10 minutes * 3) = endDate 00:30.
        assert!(body.lines().next().unwrap().contains("1735691400000000"));
    }
}

#[test]
fn indi_jsonl_aggregates_three_windows_after_carry_forward_and_gain() {
    let root = tempfile::tempdir().unwrap();
    let rows: String = (0..=30)
        .map(|index| {
            let value = 2u64.pow(index);
            format!(
                "{},{value},{value},{value},{value},{value}\n",
                1_735_689_600_000_000u64 + u64::from(index) * 120_000_000
            )
        })
        .collect();
    write_month(root.path(), 2025, 1, rows.as_bytes());
    write_month(root.path(), 2024, 12, b"");
    let client = Client::tracked(build_rocket(root.path().into())).unwrap();
    let response = client
        .post("/indi-jsonl?includeConfigMeta=true")
        .header(ContentType::JSON)
        .body(r#"{"symbol":"BTCUSDT","date":"2025-01-01T01:00:00Z","window":10,"clusters":3}"#)
        .dispatch();
    assert_eq!(response.status(), Status::Ok);
    assert_eq!(
        response.content_type(),
        Some(ContentType::new("application", "x-ndjson"))
    );
    let body = response.into_string().unwrap();
    let mut lines = body.lines();
    let meta: serde_json::Value = serde_json::from_str(lines.next().unwrap()).unwrap();
    assert_eq!(meta["endDate"], "2025-01-01T00:30:00Z");
    let windows: Vec<serde_json::Value> = lines
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    assert_eq!(windows.len(), 3);
    for (index, window) in windows.iter().enumerate() {
        assert_eq!(
            window["open_time"],
            1_735_691_400_000_000u64 + index as u64 * 600_000_000
        );
        assert_eq!(window["window"], 10);
        assert_eq!(window["interpolated"], 0.5);
        for field in ["s_open", "s_low", "v_open", "v_low"] {
            assert_eq!(window[field], 0.0);
        }
        for field in ["s_high", "s_close", "v_high", "v_close"] {
            assert_eq!(window[field], 100.0);
        }
    }
}

#[test]
fn indi_jsonl_requires_all_downloads_before_aggregation() {
    let root = tempfile::tempdir().unwrap();
    // The older month contains sufficient data to produce an aggregate,
    // but preparation of the later required month must fail first.
    write_zip(root.path());
    let blocked = archive::monthly_kline_path(root.path(), "BTCUSDT", "BTCUSDT-1m-2025-02.zip");
    std::fs::create_dir_all(blocked).unwrap();
    write_month(root.path(), 2024, 12, b"");
    let client = Client::tracked(build_rocket(root.path().into())).unwrap();
    let response = client
        .post("/indi-jsonl")
        .header(ContentType::JSON)
        .body(r#"{"symbol":"BTCUSDT","date":"2025-02-01T00:00:00Z","window":44640}"#)
        .dispatch();
    assert_eq!(response.status(), Status::ServiceUnavailable);
    assert_eq!(
        response.into_string().unwrap(),
        "Required archive download failed"
    );
}

#[test]
fn indi_jsonl_prepares_months_added_by_date_correction() {
    let root = tempfile::tempdir().unwrap();
    write_zip(root.path());
    let blocked = archive::monthly_kline_path(root.path(), "BTCUSDT", "BTCUSDT-1m-2024-12.zip");
    std::fs::create_dir_all(blocked).unwrap();

    let client = Client::tracked(build_rocket(root.path().into())).unwrap();
    let response = client
        .post("/indi-jsonl")
        .header(ContentType::JSON)
        .body(r#"{"date":"2025-01-01T00:03:00Z","symbol":"BTCUSDT","window":2}"#)
        .dispatch();

    assert_eq!(response.status(), Status::ServiceUnavailable);
}

#[test]
fn indi_jsonl_rejects_zero_window_and_omits_incomplete_groups() {
    let root = tempfile::tempdir().unwrap();
    write_zip(root.path());
    write_month(root.path(), 2024, 12, b"");
    let client = Client::tracked(build_rocket(root.path().into())).unwrap();
    let invalid = client
        .post("/indi-jsonl")
        .header(ContentType::JSON)
        .body(r#"{"symbol":"BTCUSDT","window":0}"#)
        .dispatch();
    assert_eq!(invalid.status(), Status::UnprocessableEntity);
    let response = client
        .post("/indi-jsonl")
        .header(ContentType::JSON)
        .body(r#"{"symbol":"BTCUSDT","date":"2025-01-01T00:01:00Z","window":10,"clusters":3}"#)
        .dispatch();
    assert_eq!(response.status(), Status::Ok);
    assert_eq!(response.into_string().unwrap(), "");
}

#[test]
fn oversized_windows_return_422() {
    let root = tempfile::tempdir().unwrap();
    write_month(root.path(), 2024, 12, b"");
    let client = Client::tracked(build_rocket(root.path().into())).unwrap();
    for route in ["/klines", "/klines-jsonl", "/indi-jsonl"] {
        for (window, clusters) in [(u64::MAX, 2), (i64::MAX as u64, 1)] {
            let body = format!(r#"{{"symbol":"BTCUSDT","window":{window},"clusters":{clusters}}}"#);
            let response = client
                .post(route)
                .header(ContentType::JSON)
                .body(body)
                .dispatch();
            assert_eq!(response.status(), Status::UnprocessableEntity);
        }
    }
}

#[test]
fn clusters_expand_endpoint_ranges_and_window_limit() {
    let root = tempfile::tempdir().unwrap();
    write_month(root.path(), 2025, 1,
        b"1735689600000000,1,2,3,4,5\n1735689660000000,6,7,8,9,10\n1735689720000000,6,7,8,9,10\n1735689780000000,6,7,8,9,10\n");
    write_month(root.path(), 2024, 12, b"");
    let client = Client::tracked(build_rocket(root.path().into())).unwrap();
    for route in ["/klines", "/klines-jsonl"] {
        for (clusters, window, expected) in [(1, 2, 2), (3, 2, 4), (1, 100, 4)] {
            let body = format!(
                r#"{{"symbol":"BTCUSDT","date":"2025-01-01T00:03:00Z","clusters":{clusters},"window":{window}}}"#
            );
            let response = client
                .post(route)
                .header(ContentType::JSON)
                .body(body)
                .dispatch();
            assert_eq!(response.status(), Status::Ok);
            assert_eq!(response.into_string().unwrap().lines().count(), expected);
        }
        for clusters in ["0", "-1", "1.5", "null", "\"3\"", "{}"] {
            let body = format!(r#"{{"symbol":"BTCUSDT","clusters":{clusters}}}"#);
            assert_eq!(
                client
                    .post(route)
                    .header(ContentType::JSON)
                    .body(body)
                    .dispatch()
                    .status(),
                Status::UnprocessableEntity
            );
        }
    }
}

#[test]
fn klines_rejects_schema_violations() {
    let root = tempfile::tempdir().unwrap();
    write_month(root.path(), 2024, 12, b"");
    let client = Client::tracked(build_rocket(root.path().into())).unwrap();
    for body in [
        r#"{"date":"2025-01-01T00:00:00Z"}"#,
        r#"{"date":null,"symbol":"BTCUSDT"}"#,
        r#"{"date":123,"symbol":"BTCUSDT"}"#,
        r#"{"date":"2025-01-01T00:00:00Z","extra":true,"symbol":"BTCUSDT"}"#,
        r#"{"date":"2026-11-16","symbol":"BTCUSDT"}"#,
        r#"{"date":"2026-11-16T24:00:00Z","symbol":"BTCUSDT"}"#,
        r#"{"date":"2026-11-16T14:60:00Z","symbol":"BTCUSDT"}"#,
        r#"{"date":"2025-01-01T00:00:00","symbol":"BTCUSDT"}"#,
        r#"{"date":"invalid","symbol":"BTCUSDT"}"#,
        r#"{"symbol":123}"#,
        r#"{"symbol":null}"#,
        r#"{"date":"2025-02-30T00:00:00Z","symbol":"BTCUSDT"}"#,
        r#"{"symbol":"../BTCUSDT"}"#,
    ] {
        let response = client
            .post("/klines")
            .header(ContentType::JSON)
            .body(body)
            .dispatch();
        assert_eq!(response.status(), Status::UnprocessableEntity, "{body}");
    }
}
#[test]
fn klines_handles_empty_and_corrupt_archives() {
    let root = tempfile::tempdir().unwrap();
    write_month(root.path(), 2025, 1, b"");
    write_month(root.path(), 2024, 12, b"");
    let client = Client::tracked(build_rocket(root.path().into())).unwrap();
    let body = r#"{"date":"2025-01-01T00:01:00Z","window":2,"symbol":"BTCUSDT"}"#;
    let response = client
        .post("/klines")
        .header(ContentType::JSON)
        .body(body)
        .dispatch();
    assert_eq!(response.status(), Status::Ok);
    assert_eq!(response.into_string().unwrap(), "");
    write_zip(root.path());
    let path = archive::monthly_kline_path(root.path(), "BTCUSDT", "BTCUSDT-1m-2025-01.zip");
    std::fs::write(path, b"broken zip").unwrap();
    let response = client
        .post("/klines")
        .header(ContentType::JSON)
        .body(body)
        .dispatch();
    assert_eq!(response.status(), Status::InternalServerError);
}

#[test]
fn download_failure_falls_through_to_archive_retrieval() {
    let root = tempfile::tempdir().unwrap();
    let path = archive::monthly_kline_path(root.path(), "BTCUSDT", "BTCUSDT-1m-2025-01.zip");
    std::fs::create_dir_all(path).unwrap();
    write_month(root.path(), 2024, 12, b"");
    let client = Client::tracked(build_rocket(root.path().into())).unwrap();
    let response = client
        .post("/klines")
        .header(ContentType::JSON)
        .body(r#"{"date":"2025-01-01T00:01:00Z","window":2,"symbol":"BTCUSDT"}"#)
        .dispatch();
    // The directory also fails retrieval, which retains its own HTTP 500.
    assert_eq!(response.status(), Status::InternalServerError);
    assert_eq!(response.into_string().unwrap(), "Archive retrieval failed");
}

#[test]
fn jsonl_streams_only_first_six_columns_as_numbers() {
    let root = tempfile::tempdir().unwrap();
    write_month(root.path(), 2025, 1,
        b"1735689600000000,1234567890.123456789,2.50,0.10,1.25,100.00000001,unused,unused,unused,unused,unused,unused\n1735689660000000,6,7,8,9,10,ignored\n");
    write_month(root.path(), 2024, 12, b"");
    let client = Client::tracked(build_rocket(root.path().into())).unwrap();
    let response = client
        .post("/klines-jsonl")
        .header(ContentType::JSON)
        .body(r#"{"date":"2025-01-01T00:01:00Z","window":2,"symbol":"BTCUSDT"}"#)
        .dispatch();
    assert_eq!(response.status(), Status::Ok);
    assert_eq!(
        response.content_type(),
        Some(ContentType::new("application", "x-ndjson"))
    );
    let body = response.into_string().unwrap();
    assert!(body.contains("1234567890.123456789"));
    assert!(body.ends_with('\n'));
    let rows: Vec<serde_json::Value> = body
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    assert_eq!(rows.len(), 2);
    let names = ["open_time", "open", "high", "low", "close", "volume"];
    for row in &rows {
        let object = row.as_object().unwrap();
        assert_eq!(object.len(), 7);
        assert_eq!(object["interpolated"], 0.0);
        assert!(names.iter().all(|name| object[*name].is_number()));
    }
    assert_eq!(rows[0]["open_time"].as_u64(), Some(1735689600000000));
    assert_eq!(rows[1]["open_time"].as_u64(), Some(1735689660000000));
}

#[test]
fn jsonl_handles_empty_results_and_rejects_invalid_rows_and_requests() {
    let root = tempfile::tempdir().unwrap();
    write_month(root.path(), 2025, 1, b"");
    write_month(root.path(), 2024, 12, b"");
    let client = Client::tracked(build_rocket(root.path().into())).unwrap();
    let body = r#"{"date":"2025-01-01T00:01:00Z","window":2,"symbol":"BTCUSDT"}"#;
    let response = client
        .post("/klines-jsonl")
        .header(ContentType::JSON)
        .body(body)
        .dispatch();
    assert_eq!(response.status(), Status::Ok);
    assert_eq!(response.into_string().unwrap(), "");
    for row in [
        "1735689600000000,1,2",
        "1735689600000000,NaN,2,3,4,5",
        "1735689600000000,1,2,3,4,Infinity",
    ] {
        write_month(root.path(), 2025, 1, row.as_bytes());
        let response = client
            .post("/klines-jsonl")
            .header(ContentType::JSON)
            .body(body)
            .dispatch();
        assert_eq!(response.status(), Status::InternalServerError);
    }
    let response = client
        .post("/klines-jsonl")
        .header(ContentType::JSON)
        .body(r#"{"date":"2025-01-01T00:00:00Z"}"#)
        .dispatch();
    assert_eq!(response.status(), Status::UnprocessableEntity);
}

#[test]
fn jsonl_carry_forward_carries_values_only_between_real_rows() {
    let root = tempfile::tempdir().unwrap();
    write_month(
        root.path(),
        2025,
        1,
        b"1735689660000000,1.1234567890123456789,2,3,4,5\n1735689840000000,6,7,8,9,10\n",
    );
    write_month(root.path(), 2024, 12, b"");
    let client = Client::tracked(build_rocket(root.path().into())).unwrap();
    let body = r#"{"date":"2025-01-01T00:05:00Z","window":6,"symbol":"BTCUSDT"}"#;
    for (query, expected) in [
        ("", 2),
        ("?carry-forward=false", 2),
        ("?carry-forward=true", 4),
    ] {
        let response = client
            .post(format!("/klines-jsonl{query}"))
            .header(ContentType::JSON)
            .body(body)
            .dispatch();
        assert_eq!(response.status(), Status::Ok);
        let output = response.into_string().unwrap();
        let rows: Vec<serde_json::Value> = output
            .lines()
            .map(|line| serde_json::from_str(line).unwrap())
            .collect();
        assert_eq!(rows.len(), expected);
        assert_eq!(rows[0]["open_time"], 1735689660000000_u64);
        assert_eq!(rows.last().unwrap()["open_time"], 1735689840000000_u64);
        if query == "?carry-forward=true" {
            for (index, row) in rows.iter().enumerate() {
                assert_eq!(
                    row["open_time"],
                    1735689660000000_u64 + index as u64 * 60_000_000
                );
            }
            assert_eq!(rows[0]["interpolated"], 0.0);
            assert_eq!(rows[3]["interpolated"], 0.0);
            for row in &rows[1..3] {
                assert_eq!(row["interpolated"], 1.0);
                for name in ["open", "high", "low", "close", "volume"] {
                    assert_eq!(row[name], rows[0][name]);
                }
            }
            assert_eq!(rows[3]["open"], 6);
        }
    }
}

#[test]
fn jsonl_carry_forward_keeps_microseconds_across_2025_boundary() {
    let root = tempfile::tempdir().unwrap();
    write_month(root.path(), 2024, 12, b"1735689480000000,1,2,3,4,5\n");
    write_month(root.path(), 2025, 1, b"1735689720000000,6,7,8,9,10\n");
    let client = Client::tracked(build_rocket(root.path().into())).unwrap();
    let response = client
        .post("/klines-jsonl?carry-forward=true")
        .header(ContentType::JSON)
        .body(r#"{"date":"2025-01-01T00:02:00Z","window":5,"symbol":"BTCUSDT"}"#)
        .dispatch();
    assert_eq!(response.status(), Status::Ok);
    let output = response.into_string().unwrap();
    let rows: Vec<serde_json::Value> = output
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    let timestamps: Vec<u64> = rows
        .iter()
        .map(|row| row["open_time"].as_u64().unwrap())
        .collect();
    assert_eq!(
        timestamps,
        [
            1735689480000000,
            1735689540000000,
            1735689600000000,
            1735689660000000,
            1735689720000000
        ]
    );
    for row in &rows[1..4] {
        assert_eq!(row["close"], 4);
    }
    assert_eq!(rows[4]["close"], 9);
}

#[test]
fn jsonl_gain_uses_consecutive_rows_and_former_timestamps() {
    let root = tempfile::tempdir().unwrap();
    write_month(root.path(), 2025, 1, b"1735689600000000,100,200,80,100,0\n1735689660000000,125,100,100,100,5\n1735689720000000,100,200,80,50,0\n");
    write_month(root.path(), 2024, 12, b"");
    let client = Client::tracked(build_rocket(root.path().into())).unwrap();
    let body = r#"{"date":"2025-01-01T00:02:00Z","window":3,"symbol":"BTCUSDT"}"#;
    let response = client
        .post("/klines-jsonl?gain=true")
        .header(ContentType::JSON)
        .body(body)
        .dispatch();
    assert_eq!(response.status(), Status::Ok);
    let output = response.into_string().unwrap();
    let rows: Vec<serde_json::Value> = output
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    assert_eq!(
        rows,
        vec![
            serde_json::json!({"open_time":1735689600000000_u64,"open":25.0,"high":-100.0,"low":25.0,"close":0.0,"volume":null,"interpolated":0.0}),
            serde_json::json!({"open_time":1735689660000000_u64,"open":-25.0,"high":100.0,"low":-25.0,"close":-100.0,"volume":null,"interpolated":0.0}),
        ]
    );
    let response = client
        .post("/klines-jsonl?gain=false")
        .header(ContentType::JSON)
        .body(body)
        .dispatch();
    assert_eq!(response.into_string().unwrap().lines().count(), 3);
}

#[test]
fn jsonl_applies_carry_forward_before_gain_and_omits_unpaired_rows() {
    let root = tempfile::tempdir().unwrap();
    write_month(
        root.path(),
        2025,
        1,
        b"1735689600000000,100,100,100,100,100\n1735689720000000,125,125,125,125,125\n",
    );
    write_month(root.path(), 2024, 12, b"");
    let client = Client::tracked(build_rocket(root.path().into())).unwrap();
    let body = r#"{"date":"2025-01-01T00:02:00Z","window":3,"symbol":"BTCUSDT"}"#;
    let response = client
        .post("/klines-jsonl?carry-forward=true&gain=true")
        .header(ContentType::JSON)
        .body(body)
        .dispatch();
    assert_eq!(response.status(), Status::Ok);
    let output = response.into_string().unwrap();
    let rows: Vec<serde_json::Value> = output
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    assert_eq!(rows.len(), 2);
    assert_eq!(rows[0]["open_time"], 1735689600000000_u64);
    assert_eq!(rows[1]["open_time"], 1735689660000000_u64);
    assert_eq!(rows[0]["interpolated"], 0.0);
    assert_eq!(rows[1]["interpolated"], 1.0);
    for field in ["open", "high", "low", "close", "volume"] {
        assert_eq!(rows[0][field], 0.0);
        assert_eq!(rows[1][field], 25.0);
    }
    for body in [
        r#"{"date":"2025-01-01T00:00:00Z","window":1,"symbol":"BTCUSDT"}"#,
        r#"{"date":"2025-01-01T00:03:00Z","window":1,"symbol":"BTCUSDT"}"#,
    ] {
        let response = client
            .post("/klines-jsonl?gain=true")
            .header(ContentType::JSON)
            .body(body)
            .dispatch();
        assert_eq!(response.status(), Status::Ok);
        assert_eq!(response.into_string().unwrap(), "");
    }
}

#[test]
fn include_config_meta_prepends_json_line_for_klines_jsonl() {
    let root = tempfile::tempdir().unwrap();
    write_zip(root.path());
    write_month(root.path(), 2024, 12, b"");
    let client = Client::tracked(build_rocket(root.path().into())).unwrap();

    let response = client
        .post("/klines-jsonl?includeConfigMeta=true")
        .header(ContentType::JSON)
        .body(r#"{"date":"2025-01-01T00:01:00Z","symbol":"BTCUSDT","window":1,"clusters":1}"#)
        .dispatch();

    assert_eq!(response.status(), Status::Ok);
    let output = response.into_string().unwrap();
    let mut lines = output.lines();
    let meta: serde_json::Value = serde_json::from_str(lines.next().unwrap()).unwrap();
    assert_eq!(meta["startDate"], "2025-01-01T00:01:00Z");
    assert_eq!(meta["correctedStartDate"]["Match"], "2025-01-01T00:01:00Z");
    assert!(lines.next().is_some());
}

#[test]
fn include_config_meta_reports_none_when_no_past_row_exists() {
    let root = tempfile::tempdir().unwrap();
    write_month(root.path(), 2025, 1, b"1735689720000000,1,2,3,4,5\n");
    write_month(root.path(), 2024, 12, b"");
    let client = Client::tracked(build_rocket(root.path().into())).unwrap();

    let response = client
        .post("/klines?includeConfigMeta=true")
        .header(ContentType::JSON)
        .body(r#"{"date":"2025-01-01T00:01:00Z","symbol":"BTCUSDT","window":1,"clusters":1}"#)
        .dispatch();

    assert_eq!(response.status(), Status::Ok);
    let output = response.into_string().unwrap();
    let mut lines = output.lines();
    let meta: serde_json::Value = serde_json::from_str(lines.next().unwrap()).unwrap();
    assert_eq!(meta["correctedStartDate"], "None");
    assert_eq!(meta["endDate"], serde_json::Value::Null);
    assert_eq!(lines.next(), None);
}

#[rocket::async_test]
async fn streaming_errors_are_propagated_after_buffered_rows() {
    use rocket::tokio::io::AsyncReadExt;
    let (sender, receiver) = rocket::tokio::sync::mpsc::channel(1);
    let publisher = rocket::tokio::spawn(async move {
        sender.send("row".into()).await.unwrap();
        Err(anyhow::anyhow!("archive read failed"))
    });
    let mut reader =
        super::KlineReader::new(2, super::OutputFormat::Csv, receiver, Some(publisher));
    let mut output = Vec::new();
    assert!(reader.read_to_end(&mut output).await.is_err());
    assert_eq!(output, b"row\n");
}
