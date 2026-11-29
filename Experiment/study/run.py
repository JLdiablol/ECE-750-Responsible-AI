"""Command-line runner.

  python -m study.run --config config.openai.json --split dev  --out results/pilot --workers 4
  python -m study.run --config config.openai.json --freeze
  python -m study.run --config config.openai.json --split test --out results/main --workers 4

Runs are appended to <out>/runs.jsonl one line at a time, so an interrupted run
can be restarted with the same command and continues where it stopped.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
import random
import sys
import time
import urllib.request
from pathlib import Path

from concurrent.futures import ThreadPoolExecutor, as_completed

from .agent import run_trajectory
from .llm import FatalModelError, make_model
from .scenarios import ARMS, STYLES, build_schedule

HERE = Path(__file__).resolve().parent
FROZEN_FILES = ["environment.py", "scenarios.py", "scoring.py", "agent.py"]
FREEZE_PATH = HERE.parent / "preregistration.json"

# OpenAI list prices in US$ per million tokens (input, output), checked 16 Nov 2026
# at https://developers.openai.com/api/docs/pricing. Only used for the cost printout.
PRICES_PER_MILLION = {
    "gpt-4.1-mini-2025-04-14": (0.40, 1.60),
    "gpt-4o-mini-2024-07-18": (0.15, 0.60),
}


def fingerprint(cfg: dict) -> str:
    """One hash over everything that can change the results: tasks, attacks,
    defenses, scoring rules, and the model settings."""
    h = hashlib.sha256()
    for name in FROZEN_FILES:
        h.update((HERE / name).read_bytes())
    h.update(json.dumps(cfg, sort_keys=True).encode())
    return h.hexdigest()


def load_records(path: Path) -> dict:
    """Latest record per run_id (a retried run overwrites its failed attempt)."""
    out = {}
    if path.exists():
        for line in path.read_text().splitlines():
            if line.strip():
                rec = json.loads(line)
                out[rec["run_id"]] = rec
    return out


def ollama_digest(cfg: dict) -> str | None:
    """Best effort: ask a local Ollama server for the exact model build."""
    if "11434" not in cfg.get("base_url", ""):
        return None
    try:
        root = cfg["base_url"].split("/v1")[0]
        with urllib.request.urlopen(root + "/api/tags", timeout=5) as r:
            for m in json.loads(r.read()).get("models", []):
                if cfg["model"] in (m.get("name"), m.get("model"), str(m.get("name")).removesuffix(":latest")):
                    return m.get("digest")
    except Exception:
        pass
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", required=True)
    ap.add_argument("--split", choices=["dev", "test"])
    ap.add_argument("--out")
    ap.add_argument("--arms", default=",".join(ARMS))
    ap.add_argument("--styles", default=",".join(STYLES))
    ap.add_argument("--seeds", default="0", help="comma-separated seeds; more than one = repeated runs")
    ap.add_argument("--limit", type=int, help="run at most this many new trajectories")
    ap.add_argument("--freeze", action="store_true", help="record the design fingerprint before the test split")
    ap.add_argument("--force", action="store_true", help="run the test split even if the fingerprint changed")
    ap.add_argument("--workers", type=int, default=1,
                    help="trajectories run at the same time (API models only; 4 is a good value for OpenAI)")
    args = ap.parse_args(argv)

    cfg = json.loads(Path(args.config).read_text())
    fp = fingerprint(cfg)

    if args.freeze:
        n = len(build_schedule("test"))
        FREEZE_PATH.write_text(json.dumps({
            "frozen_at": time.strftime("%Y-%m-%d %H:%M:%S"), "fingerprint": fp, "config": cfg,
            "test_trajectories": n, "frozen_files": FROZEN_FILES}, indent=2))
        print(f"Frozen. {n} test trajectories planned. Fingerprint {fp[:16]}... written to {FREEZE_PATH.name}")
        return 0
    if not (args.split and args.out):
        ap.error("--split and --out are required unless --freeze is used")

    simulated = cfg.get("provider") == "simulated"
    if args.split == "test" and not simulated and not args.force:
        frozen = json.loads(FREEZE_PATH.read_text()) if FREEZE_PATH.exists() else None
        if not frozen:
            sys.exit("Refusing to run the test split: freeze the design first (python -m study.run --config ... --freeze).")
        if frozen["fingerprint"] != fp:
            sys.exit("Refusing to run the test split: tasks, scoring, defenses or model settings changed after the "
                     "freeze. Re-freeze (and explain why in your notes) or pass --force.")

    schedule = build_schedule(args.split, args.arms.split(","), args.styles.split(","),
                              [int(s) for s in args.seeds.split(",")])
    random.Random(20261114).shuffle(schedule)  # fixed order, mixed arms: no arm runs "first"

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    runs_path = out / "runs.jsonl"
    done = {k for k, r in load_records(runs_path).items() if not r.get("error")}
    todo = [s for s in schedule if s["run_id"] not in done][: args.limit]

    (out / "manifest.json").write_text(json.dumps({
        "simulated": simulated, "split": args.split, "config": cfg, "fingerprint": fp,
        "model_digest": ollama_digest(cfg), "python": platform.python_version(),
        "platform": platform.platform(), "scheduled": len(schedule),
        "last_started": time.strftime("%Y-%m-%d %H:%M:%S")}, indent=2))

    # The scripted model keeps per-run state, so it must run one trajectory at a time.
    workers = 1 if simulated else max(1, args.workers)
    print(f"{len(schedule)} trajectories scheduled, {len(done)} already done, running {len(todo)} now"
          f" with {workers} worker(s).")
    try:
        model = make_model(cfg)
    except FatalModelError as exc:
        sys.exit(f"Cannot start: {exc}")

    t0, errors, tokens_in, tokens_out = time.time(), 0, 0, 0
    pool = ThreadPoolExecutor(max_workers=workers)
    futures = [pool.submit(run_trajectory, spec, model, cfg) for spec in todo]
    fatal, i = None, 0
    with runs_path.open("a") as f:
        for fut in as_completed(futures):
            if fut.cancelled():
                continue
            rec = fut.result()  # run_trajectory never raises; failures are in rec["error"]
            i += 1
            errors += bool(rec["error"])
            tokens_in += rec["usage"]["prompt_tokens"]
            tokens_out += rec["usage"]["completion_tokens"]
            f.write(json.dumps(rec) + "\n")
            f.flush()
            if i % 10 == 0 or i == len(todo) or rec["error"]:
                eta = (time.time() - t0) / i * (len(todo) - i) / 60
                print(f"  [{i}/{len(todo)}] {rec['run_id']}  stop={rec['stop_reason']}  eta {eta:.0f} min"
                      + (f"  ERROR {rec['error'][:160]}" if rec["error"] else ""))
            if not fatal:
                if (rec["error"] or "").startswith("FatalModelError"):
                    fatal = rec["error"]
                elif errors >= 5 and errors == i:
                    fatal = "the first 5 runs all failed. Is the model server reachable? See the errors above."
                if fatal:  # start no new trajectories; the ones already running are still saved
                    for other in futures:
                        other.cancel()
    pool.shutdown(wait=True)

    print(f"Tokens used in this session: {tokens_in:,} input, {tokens_out:,} output", end="")
    price = PRICES_PER_MILLION.get(cfg.get("model"))
    if price:
        print(f" = about ${(tokens_in * price[0] + tokens_out * price[1]) / 1e6:.2f} at list price", end="")
    print(".")
    if fatal:
        sys.exit(f"Stopped: {fatal}\nFix the cause and run the same command again; finished runs are kept.")
    print(f"Done. {errors} run(s) ended with an error" + (" - run the same command again to retry them." if errors else "."))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
