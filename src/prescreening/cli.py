"""Command line entry point.

    python -m prescreening serve                          web UI on localhost:8000
    python -m prescreening extract-criteria [ID|PDF ...]  protocol -> criteria JSON
    python -m prescreening show-criteria    [ID ...]      review an extraction
    python -m prescreening screen NOTE.pdf                screen one note, all trials
    python -m prescreening warm-medications               cache RxNorm drug lookups
    python -m prescreening eval [--limit N]               score against the golden set
"""

from __future__ import annotations

import argparse
import concurrent.futures
import sys
from pathlib import Path

from . import config, evaluate, extract_criteria, rxnorm, screen as screening
from .models import (
    AbsenceSemantics,
    Determinability,
    EligibilityReport,
    EligibilityStatus,
    Trial,
)

_BADGE = {
    EligibilityStatus.ELIGIBLE: "\033[32mELIGIBLE\033[0m",
    EligibilityStatus.INELIGIBLE: "\033[31mINELIGIBLE\033[0m",
    EligibilityStatus.NEEDS_REVIEW: "\033[33mNEEDS REVIEW\033[0m",
}


def _print_trial(trial: Trial) -> None:
    print(f"\n{'=' * 78}")
    print(f"{trial.trial_id} — {trial.trial_name}")
    print(f"  sponsor           {trial.sponsor}")
    print(f"  indication        {trial.indication}")
    print(f"  protocol version  {trial.protocol_version}")
    print(f"  appendix version  {trial.appendix_version}")
    if trial.excluded_sections:
        print(f"  skipped sections  {'; '.join(trial.excluded_sections)}")
    print("=" * 78)

    for label, group in (("INCLUSION", trial.inclusion), ("EXCLUSION", trial.exclusion)):
        print(f"\n{label}")
        for c in group:
            world = "closed" if c.absence_semantics is AbsenceSemantics.CLOSED_WORLD else "OPEN"
            who = "EHR" if c.determinability is Determinability.EHR_DETERMINABLE else "CRC"
            print(f"  [{c.id}] {c.category.value:<22} absence={world:<6} answered-by={who}")
            print(f"      {c.text.strip()}")
            print(f"      why: {c.rationale.strip()}")

    print(f"\nELIGIBLE MEDICATIONS ({len(trial.medications)})")
    for m in trial.medications:
        brands = f"  [{', '.join(m.brand_names)}]" if m.brand_names else ""
        print(f"  {m.non_proprietary_name} ({m.route.value}) — {m.drug_class}{brands}")


def _print_report(report: EligibilityReport) -> None:
    p = report.patient
    print(f"\n{'-' * 78}")
    print(f"{p.patient_name} ({p.patient_id})  ×  {report.trial_id}   {_BADGE[report.status]}")
    print(f"  protocol {report.protocol_version} | appendix {report.appendix_version}")
    print("-" * 78)
    for f in report.findings:
        print(f"  [{f.criterion_id}] {f.display_label()}")
        print(f"      {f.criterion_text.strip()[:110]}")
        if f.evidence:
            print(f"      evidence: {f.evidence.strip()[:110]}")
        print(f"      {f.reasoning.strip()[:110]}")
    if report.crc_checklist:
        print("\n  Confirm with the patient at their visit:")
        for item in report.crc_checklist:
            print(f"    - {item.strip()[:110]}")


def cmd_extract(args: argparse.Namespace) -> int:
    """Each target is either a seed trial id or a path to any protocol PDF."""
    for target in args.trials or sorted(config.SEED_PROTOCOLS):
        path = Path(target)
        if path.suffix.lower() == ".pdf" and path.exists():
            print(f"Extracting from {path.name} …", file=sys.stderr)
            criteria = extract_criteria.extract_from_pdf(path)
        else:
            print(f"Extracting {target} …", file=sys.stderr)
            criteria = extract_criteria.extract(target)
        out = extract_criteria.save(criteria)
        print(f"  wrote {out}", file=sys.stderr)
        _print_trial(extract_criteria.load_trial(criteria.trial_id))
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    trials = (
        [extract_criteria.load_trial(t) for t in args.trials]
        if args.trials
        else extract_criteria.load_all_trials()
    )
    if not trials:
        print("No trials in data/trials/. Run extract-criteria first.", file=sys.stderr)
        return 1
    for trial in trials:
        _print_trial(trial)
    return 0


def cmd_screen(args: argparse.Namespace) -> int:
    trials = extract_criteria.load_active_trials()
    if not trials:
        print("No trials in data/trials/. Run extract-criteria first.", file=sys.stderr)
        return 1

    note = Path(args.note)
    if not note.exists():
        note = config.NOTES_DIR / args.note

    for report in screening.screen_all_trials(note, trials):
        _print_report(report)
        screening.save_report(report, note.name)
    return 0


def cmd_warm_medications(args: argparse.Namespace) -> int:
    """Pre-resolve every trial's medication table against RxNorm.

    Run after extracting criteria. Screening then hits the local cache instead of
    the network, so a run never depends on RxNav being reachable -- and offline,
    matching silently degrades to token overlap, which misses cases like
    'Xeljanz XR' -> tofacitinib.
    """
    names: list[str] = []
    for trial in extract_criteria.load_all_trials():
        for entry in trial.medications:
            names += [entry.non_proprietary_name, *entry.brand_names]

    unique = sorted(set(names))
    print(f"Resolving {len(unique)} distinct medication names …", file=sys.stderr)
    result = rxnorm.warm(unique)

    if result["offline"]:
        print("  RxNav unreachable — cache not fully warmed.", file=sys.stderr)
    print(f"  resolved {result['resolved']}, unresolved {result['unresolved']}")
    print(f"  cache: {rxnorm.cache_stats()}")

    if args.verbose:
        for name in unique:
            ing = rxnorm.ingredient(name)
            print(f"    {name:<34} {ing.rxcui + ' ' + ing.name if ing else '--'}")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from .server import serve

    print(f"Pre-screening UI on http://{args.host}:{args.port}", file=sys.stderr)
    serve(args.host, args.port)
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    trials = {t.trial_id: t for t in extract_criteria.load_active_trials()}
    if not trials:
        print("No trials in data/trials/. Run extract-criteria first.", file=sys.stderr)
        return 1

    cases = evaluate.load_cases()
    if args.curated_only:
        cases = [c for c in cases if c.provenance == "curated"]
    if args.limit:
        cases = cases[: args.limit]

    # One parse per note, shared across that note's trials.
    by_note: dict[str, list[evaluate.Case]] = {}
    for case in cases:
        by_note.setdefault(case.note_file, []).append(case)

    print(f"Screening {len(by_note)} notes × {len(trials)} trials …", file=sys.stderr)

    def run(note_file: str) -> list[evaluate.CaseResult]:
        facts = screening.parse_note(config.NOTES_DIR / note_file)
        out = []
        for case in by_note[note_file]:
            trial = trials.get(case.trial_id)
            if trial is None:
                continue
            out.append(evaluate.score_case(case, screening.screen(facts, trial)))
        return out

    results: list[evaluate.CaseResult] = []
    with concurrent.futures.ThreadPoolExecutor(args.concurrency) as pool:
        for batch in pool.map(run, by_note):
            results.extend(batch)
            print(".", end="", file=sys.stderr, flush=True)
    print(file=sys.stderr)

    print(evaluate.Summary(results).render())
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="prescreening")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("extract-criteria", help="protocol PDF -> structured criteria")
    p.add_argument("trials", nargs="*", help="seed trial ids or protocol PDF paths")
    p.set_defaults(func=cmd_extract)

    p = sub.add_parser("show-criteria", help="print a saved extraction for review")
    p.add_argument("trials", nargs="*")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("screen", help="screen one progress note against all active trials")
    p.add_argument("note", help="path to a progress note PDF, or its filename")
    p.set_defaults(func=cmd_screen)

    p = sub.add_parser("warm-medications", help="pre-resolve trial drugs against RxNorm")
    p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(func=cmd_warm_medications)

    p = sub.add_parser("serve", help="run the web UI")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("eval", help="score the pipeline against the golden set")
    p.add_argument("--limit", type=int, help="cap the number of patient-trial cases")
    p.add_argument("--curated-only", action="store_true", help="skip provisional labels")
    p.add_argument("--concurrency", type=int, default=4)
    p.set_defaults(func=cmd_eval)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
