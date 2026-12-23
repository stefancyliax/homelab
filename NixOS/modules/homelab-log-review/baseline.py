#!/usr/bin/env python3
"""Persistent 90-day rolling log-pattern baseline and quick-mute CLI for agent-node.

Manages two JSON files under STATE_DIR (default `/home/kay/.local/state/homelab-log-review`):
  - `baseline.json`: 90-day rolling daily counts per normalized pattern signatureId.
  - `muted-patterns.json`: User-muted patterns managed interactively via Matrix or CLI.

Subcommands:
  ingest      Ingest JSON output from Executor's `homelab-logs.detectAnomalies`,
              update `baseline.json`, apply `muted-patterns.json` and 90-day history,
              and print the re-classified anomaly summary to stdout.
  mute        Add a mute rule by `--signature-id` and/or `--host`/`--source`/`--regex`.
  unmute      Remove a mute rule by `--id` or `--signature-id`.
  list-mutes  Print all active mute rules.
  status      Print baseline statistics (runs, tracked patterns, date range, mutes).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

DEFAULT_STATE_DIR = Path("/home/kay/.local/state/homelab-log-review")
RETENTION_DAYS = 90


def get_state_dir(override: str | None) -> Path:
    if override:
        return Path(override)
    env_dir = os.environ.get("HOMELAB_LOG_STATE_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    return DEFAULT_STATE_DIR


def load_json_file(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    if not path.is_file():
        return json.loads(json.dumps(default))
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else json.loads(json.dumps(default))
    except Exception:
        return json.loads(json.dumps(default))


def save_json_file(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def parse_date_str(raw: str | None) -> str:
    if raw:
        dt.date.fromisoformat(raw.strip())
        return raw.strip()
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")


def extract_anomaly_payload(raw_data: Any) -> dict[str, Any]:
    """Unwrap either a direct detectAnomalies payload or an Executor MCP result wrapper."""
    if not isinstance(raw_data, dict):
        raise ValueError("Input JSON must be an object")
    if any(k in raw_data for k in ("newPatterns", "spikingPatterns", "recurringPatterns", "infrequentPatterns")):
        return raw_data
    # Handle Executor call/execute envelope: { execution: { value: { value: ... } } }
    execution = raw_data.get("execution")
    if isinstance(execution, dict):
        val = execution.get("value")
        if isinstance(val, dict):
            if "value" in val and isinstance(val["value"], dict):
                return extract_anomaly_payload(val["value"])
            return extract_anomaly_payload(val)
    if "value" in raw_data and isinstance(raw_data["value"], dict):
        return extract_anomaly_payload(raw_data["value"])
    raise ValueError("Input JSON does not look like a detectAnomalies result")


def match_mute_rule(pattern: dict[str, Any], rules: list[dict[str, Any]]) -> dict[str, Any] | None:
    sig_id = str(pattern.get("signatureId", ""))
    host = str(pattern.get("host", ""))
    source = str(pattern.get("source", ""))
    pat_text = str(pattern.get("pattern", ""))
    sample_text = str(pattern.get("sample", ""))

    for rule in rules:
        if not isinstance(rule, dict):
            continue
        r_sig = rule.get("signature_id")
        r_host = rule.get("host")
        r_source = rule.get("source")
        r_regex = rule.get("regex")

        if r_sig and r_sig != sig_id:
            continue
        if r_host and r_host != host:
            continue
        if r_source and r_source != source:
            continue
        if r_regex:
            try:
                if not (re.search(r_regex, pat_text, re.IGNORECASE) or re.search(r_regex, sample_text, re.IGNORECASE)):
                    continue
            except re.error:
                continue
        if any((r_sig, r_host, r_source, r_regex)):
            return rule
    return None


def prune_baseline(baseline: dict[str, Any], today_str: str) -> None:
    today = dt.date.fromisoformat(today_str)
    cutoff = (today - dt.timedelta(days=RETENTION_DAYS)).isoformat()
    patterns = baseline.get("patterns")
    if not isinstance(patterns, dict):
        baseline["patterns"] = {}
        return
    to_delete: list[str] = []
    for sig_id, entry in patterns.items():
        if not isinstance(entry, dict):
            to_delete.append(sig_id)
            continue
        daily = entry.get("daily_counts")
        if not isinstance(daily, dict):
            to_delete.append(sig_id)
            continue
        kept = {d: int(c) for d, c in daily.items() if isinstance(d, str) and d >= cutoff and int(c) > 0}
        if not kept:
            to_delete.append(sig_id)
            continue
        entry["daily_counts"] = dict(sorted(kept.items()))
        entry["days_seen"] = sorted(kept.keys())
        entry["first_seen"] = entry["days_seen"][0]
        entry["last_seen"] = entry["days_seen"][-1]
        entry["total_count"] = sum(kept.values())
    for sig_id in to_delete:
        del patterns[sig_id]


def cmd_ingest(args: argparse.Namespace) -> int:
    state_dir = get_state_dir(args.state_dir)
    baseline_path = state_dir / "baseline.json"
    mutes_path = state_dir / "muted-patterns.json"

    raw_text = Path(args.input).read_text(encoding="utf-8") if args.input else sys.stdin.read()
    if not raw_text.strip():
        raise ValueError("Empty input; pipe detectAnomalies JSON on stdin or pass --input FILE")
    payload = extract_anomaly_payload(json.loads(raw_text))

    today_str = parse_date_str(args.date)
    baseline = load_json_file(baseline_path, {"version": 1, "runs": 0, "patterns": {}})
    mutes_doc = load_json_file(mutes_path, {"version": 1, "rules": []})
    rules: list[dict[str, Any]] = mutes_doc.get("rules") if isinstance(mutes_doc.get("rules"), list) else []
    patterns_db: dict[str, Any] = baseline.setdefault("patterns", {})

    prune_baseline(baseline, today_str)

    # Combine all pattern buckets from detectAnomalies, preserving unique signatureIds.
    seen_in_run: dict[str, dict[str, Any]] = {}
    for bucket in ("newPatterns", "spikingPatterns", "infrequentPatterns", "recurringPatterns"):
        items = payload.get(bucket)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            sig_id = str(item.get("signatureId", "")).strip()
            if not sig_id:
                continue
            if sig_id not in seen_in_run:
                seen_in_run[sig_id] = dict(item)

    new_out: list[dict[str, Any]] = []
    spike_out: list[dict[str, Any]] = []
    infreq_out: list[dict[str, Any]] = []
    periodic_out: list[dict[str, Any]] = []
    recurring_out: list[dict[str, Any]] = []
    muted_out: list[dict[str, Any]] = []

    for sig_id, item in seen_in_run.items():
        count = int(item.get("count", 0))
        loki_novelty = str(item.get("novelty", "new"))
        prior = patterns_db.get(sig_id) if isinstance(patterns_db.get(sig_id), dict) else None

        prior_daily: dict[str, int] = {}
        if prior and isinstance(prior.get("daily_counts"), dict):
            prior_daily = {
                d: int(c) for d, c in prior["daily_counts"].items() if isinstance(d, str) and d < today_str and int(c) > 0
            }

        hist_days = len(prior_daily)
        hist_max = max(prior_daily.values()) if prior_daily else 0
        hist_avg = round(sum(prior_daily.values()) / hist_days, 1) if hist_days > 0 else 0.0
        hist_first = min(prior_daily.keys()) if prior_daily else None
        hist_last = max(prior_daily.keys()) if prior_daily else None

        enriched = dict(item)
        enriched["historyDaysSeen"] = hist_days
        enriched["historyAvgOnActiveDays"] = hist_avg
        enriched["historyMaxPerDay"] = hist_max
        if hist_first:
            enriched["historyFirstSeen"] = hist_first
        if hist_last:
            enriched["historyLastSeen"] = hist_last

        mute_hit = match_mute_rule(item, rules)
        if mute_hit is not None:
            enriched["classification"] = "muted"
            enriched["muteId"] = mute_hit.get("id")
            enriched["muteReason"] = mute_hit.get("reason", "")
            muted_out.append(enriched)
        else:
            if loki_novelty == "new":
                if hist_days == 0:
                    cls = "new"
                elif count >= 5 and count > max(hist_max * 1.5, hist_avg * 3, 4):
                    cls = "spike"
                elif hist_days >= 2:
                    cls = "known_periodic"
                else:
                    cls = "infrequent"
            elif loki_novelty == "spike":
                if hist_days >= 3 and count <= hist_max * 1.25:
                    cls = "recurring"
                else:
                    cls = "spike"
            else:
                cls = loki_novelty

            enriched["classification"] = cls
            if cls == "new":
                new_out.append(enriched)
            elif cls == "spike":
                spike_out.append(enriched)
            elif cls == "known_periodic":
                periodic_out.append(enriched)
            elif cls == "infrequent":
                infreq_out.append(enriched)
            else:
                recurring_out.append(enriched)

        # Record today's observation in the 90-day baseline (even if muted, so stats stay accurate).
        if not args.dry_run:
            entry = patterns_db.get(sig_id)
            if not isinstance(entry, dict):
                entry = {
                    "host": item.get("host", "unknown"),
                    "job": item.get("job", "unknown"),
                    "source": item.get("source", "unknown"),
                    "level": item.get("level", "unknown"),
                    "pattern": item.get("pattern", ""),
                    "sample": item.get("sample", ""),
                    "daily_counts": {},
                }
                patterns_db[sig_id] = entry
            entry["level"] = item.get("level", entry.get("level", "unknown"))
            entry["sample"] = item.get("sample", entry.get("sample", ""))
            daily_counts = entry.setdefault("daily_counts", {})
            daily_counts[today_str] = max(int(daily_counts.get(today_str, 0)), count)

    if not args.dry_run:
        baseline["runs"] = int(baseline.get("runs", 0)) + 1
        baseline["last_ingest_date"] = today_str
        prune_baseline(baseline, today_str)
        save_json_file(baseline_path, baseline)

    def compact_summary(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {
                "signatureId": x.get("signatureId"),
                "host": x.get("host"),
                "source": x.get("source"),
                "level": x.get("level"),
                "count": x.get("count"),
                "baselineDaysSeen": x.get("baselineDaysSeen", 0),
                "historyDaysSeen": x.get("historyDaysSeen", 0),
                "muteId": x.get("muteId"),
                "muteReason": x.get("muteReason"),
                "pattern": str(x.get("pattern", ""))[:160],
            }
            for x in items
        ]

    output = {
        "date": today_str,
        "start": payload.get("start"),
        "end": payload.get("end"),
        "baselineRuns": baseline.get("runs", 0),
        "trackedPatterns90d": len(patterns_db),
        "activeMutes": len(rules),
        "activeHosts": payload.get("activeHosts", []),
        "silentHostsFromBaseline": payload.get("silentHostsFromBaseline", []),
        "counts": {
            "new": len(new_out),
            "spike": len(spike_out),
            "infrequent": len(infreq_out),
            "knownPeriodic": len(periodic_out),
            "recurring": len(recurring_out),
            "muted": len(muted_out),
        },
        "newPatterns": new_out,
        "spikingPatterns": spike_out,
        "infrequentPatterns": infreq_out,
        "knownPeriodicSummary": compact_summary(periodic_out),
        "recurringSummary": compact_summary(recurring_out),
        "mutedSummary": compact_summary(muted_out),
    }
    print(json.dumps(output, indent=2, ensure_ascii=False))
    return 0


def cmd_mute(args: argparse.Namespace) -> int:
    if not any((args.signature_id, args.regex, args.source)):
        raise ValueError("Provide at least --signature-id, --regex, or --source")
    if args.regex:
        re.compile(args.regex, re.IGNORECASE)

    state_dir = get_state_dir(args.state_dir)
    baseline = load_json_file(state_dir / "baseline.json", {"version": 1, "runs": 0, "patterns": {}})
    mutes_path = state_dir / "muted-patterns.json"
    mutes_doc = load_json_file(mutes_path, {"version": 1, "rules": []})
    rules: list[dict[str, Any]] = mutes_doc.setdefault("rules", [])

    # Check for duplicate
    for existing in rules:
        if (
            existing.get("signature_id") == args.signature_id
            and existing.get("host") == args.host
            and existing.get("source") == args.source
            and existing.get("regex") == args.regex
        ):
            print(json.dumps({"status": "already_exists", "rule": existing}, indent=2, ensure_ascii=False))
            return 0

    used_nums = []
    for r in rules:
        m = re.fullmatch(r"mute-(\d+)", str(r.get("id", "")))
        if m:
            used_nums.append(int(m.group(1)))
    next_id = f"mute-{(max(used_nums) + 1) if used_nums else 1}"

    rule: dict[str, Any] = {
        "id": next_id,
        "reason": args.reason.strip(),
        "added_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if args.signature_id:
        rule["signature_id"] = args.signature_id.strip()
        known = baseline.get("patterns", {}).get(rule["signature_id"])
        if isinstance(known, dict):
            rule["pattern_preview"] = str(known.get("pattern", ""))[:160]
            if not args.host and known.get("host"):
                rule["host"] = known["host"]
            if not args.source and known.get("source"):
                rule["source"] = known["source"]
    if args.host:
        rule["host"] = args.host.strip()
    if args.source:
        rule["source"] = args.source.strip()
    if args.regex:
        rule["regex"] = args.regex

    rules.append(rule)
    save_json_file(mutes_path, mutes_doc)
    print(json.dumps({"status": "muted", "rule": rule}, indent=2, ensure_ascii=False))
    return 0


def cmd_unmute(args: argparse.Namespace) -> int:
    if not args.id and not args.signature_id:
        raise ValueError("Provide --id or --signature-id")
    state_dir = get_state_dir(args.state_dir)
    mutes_path = state_dir / "muted-patterns.json"
    mutes_doc = load_json_file(mutes_path, {"version": 1, "rules": []})
    rules: list[dict[str, Any]] = mutes_doc.get("rules", [])

    kept: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    for r in rules:
        if (args.id and r.get("id") == args.id) or (args.signature_id and r.get("signature_id") == args.signature_id):
            removed.append(r)
        else:
            kept.append(r)

    if not removed:
        print(json.dumps({"status": "not_found", "removed": []}, indent=2, ensure_ascii=False))
        return 0

    mutes_doc["rules"] = kept
    save_json_file(mutes_path, mutes_doc)
    print(json.dumps({"status": "unmuted", "removed": removed}, indent=2, ensure_ascii=False))
    return 0


def cmd_list_mutes(args: argparse.Namespace) -> int:
    state_dir = get_state_dir(args.state_dir)
    mutes_doc = load_json_file(state_dir / "muted-patterns.json", {"version": 1, "rules": []})
    print(json.dumps({"rules": mutes_doc.get("rules", [])}, indent=2, ensure_ascii=False))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    state_dir = get_state_dir(args.state_dir)
    baseline = load_json_file(state_dir / "baseline.json", {"version": 1, "runs": 0, "patterns": {}})
    mutes_doc = load_json_file(state_dir / "muted-patterns.json", {"version": 1, "rules": []})
    patterns = baseline.get("patterns", {})
    all_dates: list[str] = []
    for entry in patterns.values():
        if isinstance(entry, dict) and isinstance(entry.get("days_seen"), list):
            all_dates.extend(str(d) for d in entry["days_seen"])
    top_recurring = sorted(
        (
            {
                "signatureId": sig,
                "host": e.get("host"),
                "source": e.get("source"),
                "daysSeen": len(e.get("days_seen", [])),
                "totalCount": e.get("total_count", 0),
                "pattern": str(e.get("pattern", ""))[:120],
            }
            for sig, e in patterns.items()
            if isinstance(e, dict)
        ),
        key=lambda x: (x["daysSeen"], x["totalCount"]),
        reverse=True,
    )[:15]
    print(
        json.dumps(
            {
                "stateDir": str(state_dir),
                "retentionDays": RETENTION_DAYS,
                "runs": baseline.get("runs", 0),
                "lastIngestDate": baseline.get("last_ingest_date"),
                "trackedPatterns": len(patterns),
                "oldestDate": min(all_dates) if all_dates else None,
                "newestDate": max(all_dates) if all_dates else None,
                "activeMutes": len(mutes_doc.get("rules", [])),
                "topRecurring": top_recurring,
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="homelab-log-baseline")
    p.add_argument("--state-dir", default=None, help="Override state directory")
    sub = p.add_subparsers(dest="command", required=True)

    p_in = sub.add_parser("ingest", help="Ingest detectAnomalies JSON and update 90-day baseline")
    p_in.add_argument("--date", default=None, help="Scan date YYYY-MM-DD (default today UTC)")
    p_in.add_argument("--input", default=None, help="JSON file path (defaults to stdin)")
    p_in.add_argument("--dry-run", action="store_true", help="Classify without writing baseline.json")
    p_in.set_defaults(func=cmd_ingest)

    p_m = sub.add_parser("mute", help="Mute a recurring pattern locally")
    p_m.add_argument("--signature-id", default=None, help="Exact 12-char signatureId")
    p_m.add_argument("--host", default=None, help="Optional host filter")
    p_m.add_argument("--source", default=None, help="Optional container/unit filter")
    p_m.add_argument("--regex", default=None, help="Optional case-insensitive regex against pattern/sample")
    p_m.add_argument("--reason", required=True, help="Short reason why this pattern is expected")
    p_m.set_defaults(func=cmd_mute)

    p_u = sub.add_parser("unmute", help="Remove a local mute rule")
    p_u.add_argument("--id", default=None, help="Mute rule ID (e.g. mute-1)")
    p_u.add_argument("--signature-id", default=None, help="Remove mute(s) matching signatureId")
    p_u.set_defaults(func=cmd_unmute)

    p_l = sub.add_parser("list-mutes", help="List active local mute rules")
    p_l.set_defaults(func=cmd_list_mutes)

    p_s = sub.add_parser("status", help="Show 90-day baseline statistics")
    p_s.set_defaults(func=cmd_status)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        raise SystemExit(1)
