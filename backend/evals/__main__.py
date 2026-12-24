"""Run the evaluation (M15). From backend/:

    python -m evals                         rules-only, every scenario
    python -m evals --smoke                 the small subset CI runs
    python -m evals --only easy-01,typo-03  some scenarios
    python -m evals --mode hybrid           LLM replies replayed from the recording
    python -m evals --mode both             rules-only and hybrid, compared
    python -m evals --mode hybrid --llm live --record
                                            REAL LLM calls to the provider(s) in
                                            backend/.env; replies are recorded

Rules-only and replay runs make no network connection at all (anything
that is not this machine is refused). Only ``--llm live`` reaches the
configured LLM provider(s); the websites are always the local fixtures.
The report goes to artifacts/evals/<time>/ (report.md, results.json).
"""

from __future__ import annotations

import argparse
import socket
import sys
from datetime import datetime
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
DEFAULT_RECORDING = Path(__file__).resolve().parent / "recordings" / "hybrid.json"


def block_network() -> None:
    """Refuse every connection that leaves this machine."""
    original = socket.socket.connect

    def guarded(self, address):
        host = str(address[0]) if isinstance(address, tuple) else ""
        if isinstance(address, tuple) and not (host in ("localhost", "::1") or host.startswith("127.")):
            raise OSError(f"The evaluation is offline; refused a connection to {address!r}.")
        return original(self, address)

    socket.socket.connect = guarded


def parse(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m evals", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--mode", choices=("rules", "hybrid", "both"), default="rules")
    p.add_argument("--llm", choices=("replay", "live"), default="replay",
                   help="where hybrid gets its LLM replies (default: the recording)")
    p.add_argument("--record", action="store_true", help="with --llm live: save the replies")
    p.add_argument("--recording", type=Path, default=DEFAULT_RECORDING)
    p.add_argument("--smoke", action="store_true", help="only the small CI subset")
    p.add_argument("--only", default="", help="comma-separated scenario ids")
    p.add_argument("--category", default="", help="only this category")
    p.add_argument("--out", type=Path, default=None)
    p.add_argument("--verbose", action="store_true", help="show the app's logs")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse(sys.argv[1:] if argv is None else argv)
    if args.record and args.llm != "live":
        print("--record needs --llm live.", file=sys.stderr)
        return 2
    live = args.mode != "rules" and args.llm == "live"
    if not live:
        block_network()

    from app.core.config import settings
    from evals import scenarios as catalogue
    from evals.llm import EvalLLM, Recording
    from evals.report import write
    from evals.runner import TODAY, Harness

    if not args.verbose:
        settings.LOG_LEVEL = "WARNING"
    chosen = list(catalogue.SCENARIOS)
    if args.smoke:
        chosen = catalogue.smoke()
    if args.only:
        chosen = catalogue.by_id([i.strip() for i in args.only.split(",") if i.strip()])
    if args.category:
        chosen = [s for s in chosen if s.category == args.category]
    if not chosen:
        print("No scenario selected.", file=sys.stderr)
        return 2

    modes = ["rules", "hybrid"] if args.mode == "both" else [args.mode]
    recording = None
    if "hybrid" in modes:
        if live:
            from app.llm.factory import build_llm_client, configured_providers

            providers = configured_providers(settings)
            if not providers:
                print("No LLM provider is configured in backend/.env.", file=sys.stderr)
                return 2
            print("LIVE LLM calls to: " + ", ".join(f"{c.provider}/{c.model}" for c in providers))
            recording = Recording.load(args.recording) if args.record else None
            hybrid_llm = EvalLLM("live", inner=build_llm_client(settings), recording=recording)
        else:
            if not args.recording.exists():
                print(f"No recording at {args.recording}. Make one with "
                      "--mode hybrid --llm live --record (real LLM calls).", file=sys.stderr)
                return 2
            hybrid_llm = EvalLLM("replay", recording=Recording.load(args.recording))

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = args.out or (BACKEND / "artifacts" / "evals" / stamp)
    runs = {}
    for mode in modes:
        llm = EvalLLM("disabled") if mode == "rules" else hybrid_llm
        results = []
        with Harness(llm, work_dir=out / "work" / mode, mode=mode) as harness:
            for scenario in chosen:
                result = harness.run(scenario)
                results.append(result)
                mark = "pass" if result.passed else "FAIL"
                print(f"[{mode}] {scenario.id:<16} {mark}  {result.stage:<12} {result.seconds:>6.1f} s"
                      + ("" if result.passed else f"  {result.problems[0]}"), flush=True)
        runs[mode] = results
    if recording is not None:
        recording.save(args.recording)
        print(f"Recorded {len(recording.entries)} replies to {args.recording}")

    llm_note = {"replay": f"hybrid: LLM replies replayed from {args.recording.name}",
                "live": "hybrid: LIVE calls to the configured LLM provider(s)"}[args.llm]
    notes = [
        f"Run {stamp}; {len(chosen)} scenario(s); fixtures only (local site and shop); today pinned to {TODAY}.",
        "rules: no LLM at all." if "rules" in modes else "",
        llm_note if "hybrid" in modes else "",
        "Every commit is a dry run that stops at the safety gate.",
    ]
    report = write(out, runs, title="AgentForge evaluation", notes=[n for n in notes if n])
    print(f"Report: {report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
