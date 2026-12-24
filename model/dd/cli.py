"""Command line entry points.

    python -m dd.cli ingest              # warm the nflverse cache
    python -m dd.cli panel               # build the point-in-time training panel
    python -m dd.cli backtest            # expanding-window backtest + metrics
    python -m dd.cli carryover           # 'does the play-caller's style travel?'
    python -m dd.cli predict             # write the eight week-1 lists
    python -m dd.cli week 2              # week 2 onward, from the in-season model
    python -m dd.cli skeleton            # regenerate config/playcallers.csv
"""
from __future__ import annotations

import sys
import warnings

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

from . import benchmark, dataset, evaluate, ingest, pipeline, playcaller as pc, scheme
from .config import (BACKTEST_SEASONS, CACHE, LIST_DEPTH, LISTS, OUTPUTS, POSITIONS,
                     PUBLISH_DEPTH, PUBLISH_MIN_PROJ,
                     SCHEME_FIRST_SEASON, TARGET_SEASON, TARGET_WEEK)
from .scheme import DEF_DIMS, OFF_DIMS

TRAIN_SEASONS = range(pipeline.FIRST_TRAIN_SEASON, TARGET_SEASON)


def cmd_ingest():
    ingest.warm_cache()


def cmd_panel():
    panel = pipeline.build_panel(TRAIN_SEASONS, refresh=True)
    panel = pipeline.attach_consensus(panel)
    panel.to_parquet(CACHE / "panel.parquet")
    print(f"panel: {panel.shape[0]} player-weeks, {panel.shape[1]} columns, "
          f"seasons {panel.season.min()}-{panel.season.max()}")


def _panel():
    p = CACHE / "panel_allweeks.parquet"
    if not p.exists():
        cmd_panel()
    return pd.read_parquet(p)


def cmd_backtest():
    panel = _panel()
    res = pipeline.backtest(panel, verbose=True)
    out = OUTPUTS / "backtest"
    out.mkdir(parents=True, exist_ok=True)
    res.to_csv(out / "per_season.csv", index=False)

    preds = pd.read_parquet(CACHE / "backtest_preds.parquet")
    rows = []
    for (pos, sc), g in preds.groupby(["position", "scoring"]):
        for season, gs in g.groupby("season"):
            gs = gs.copy()
            gs["model_rank"] = gs["proj"].rank(ascending=False, method="first")
            if gs["consensus_rank"].notna().sum() < 20:
                continue
            depth = LIST_DEPTH[pos]
            pool = gs[(gs.model_rank <= depth) | (gs.consensus_rank <= depth)]
            cmp = evaluate.compare(pool, f"actual_{sc}",
                                   {"model": "proj", "consensus": "consensus_rank",
                                    "prior_ppg": "ppg_ppr"}, k=12)
            for src in cmp.index:
                rows.append({"position": pos, "scoring": sc, "season": season, "source": src,
                             **cmp.loc[src].to_dict()})
    head = pd.DataFrame(rows)
    head.to_csv(out / "head_to_head.csv", index=False)
    # MAE is omitted from the head-to-head: consensus publishes a rank, not a
    # points projection, so a points error is undefined for it.
    summary = head.groupby(["position", "scoring", "source"])[
        ["spearman", "ndcg@12", "top12_overlap", "regret@12"]].mean().round(3)
    summary.to_csv(out / "summary.csv")
    print(summary.to_string())


def cmd_carryover():
    off, dfn = dataset.fingerprints()
    reg = dataset.regime_table()
    out = OUTPUTS / "carryover"
    out.mkdir(parents=True, exist_ok=True)
    for side, fp, dims in (("off", off, OFF_DIMS), ("def", dfn, DEF_DIMS)):
        proj, model, rep = pc.project(fp, reg, side, dims, TARGET_SEASON)
        rep.to_csv(out / f"{side}_carryover_coefficients.csv", index=False)
        proj.to_csv(out / f"{side}_projected_scheme_{TARGET_SEASON}.csv", index=False)
        cols = [c for c in ["dim", "cont_team_lag", "cont_r2", "cont_n",
                            "chg_team_lag", "chg_caller_prior", "chg_r2", "chg_n"]
                if c in rep.columns]
        print(f"\n=== {side.upper()} carryover ===")
        print(rep[cols].round(3).to_string(index=False))


def cmd_predict():
    panel = _panel()
    rows = dataset.build_rows(TARGET_SEASON)
    cons = benchmark.preseason_consensus(TARGET_SEASON)
    rows = rows.merge(cons[["player_id", "consensus_rank"]], on="player_id", how="left")
    # Ranked well past the published depth. A tight end promoted on Tuesday is
    # not in the top 36 on Monday, and without the men just off the list there
    # is nothing to promote him from but an invented row.
    lists = pipeline.predict_week1(panel, rows, TARGET_SEASON)

    outdir = OUTPUTS / str(TARGET_SEASON) / f"week-{TARGET_WEEK:02d}"
    outdir.mkdir(parents=True, exist_ok=True)
    for (pos, scoring), df in lists.items():
        # Everything scripts/build-weekly-notes.py reads, plus what the lists
        # themselves show. Trimming this quietly guts the takes rather than
        # failing: the note builder asks for each column with .get(), so a
        # missing one reads as absent and its whole clause disappears. That is
        # how the opponent's defence, the goal-line work and every injury flag
        # went silently missing from a published week.
        keep = ["rank_data", "player_id", "player_name", "team", "opponent", "is_home",
                "proj", "floor_q20", "median_q50", "ceiling_q90", "p_top12",
                "consensus_rank", "depth_rank",
                "expected_targets", "expected_carries", "expected_rz_targets",
                "expected_gl_carries", "expected_pass_att", "expected_pass_yards",
                "target_share_eb", "snap_share_eb",
                "implied_team_total",
                # The league-wide ranks the takes quote are derived from these
                # in scripts/build-weekly-notes.py, where they can be ranked
                # across all 32 teams rather than across one position's list.
                "opp_prev_def_epa_pass", "opp_prev_def_epa_rush",
                "off_continuity", "hc_continuity", "hc_change", "changed_team",
                "is_rookie", "is_out", "is_questionable", "practice_status", "learner",
            # Set when model/data/role.csv priced him on another role.
            "role_basis", "role_from", "role_weight", "role_absent",
            "role_starts", "role_start_att", "role_start_car", "role_lambda",
            "weather_adj", "weather_desc"]
        keep = [c for c in keep if c in df.columns]
        out = df[keep].copy()
        out["delta_vs_consensus"] = out["consensus_rank"] - out["rank_data"]
        out = out.round(3)
        path = outdir / f"{pos.lower()}_{scoring}.csv"
        pub = published(out, pos)
        pub.to_csv(path, index=False)
        pool = outdir / f"{pos.lower()}_{scoring}_pool.csv"
        out.to_csv(pool, index=False)
        print(f"  wrote {path.relative_to(OUTPUTS.parent)}  "
              f"({len(pub)} players, {len(out)} in the pool)")


def published(out: pd.DataFrame, pos: str) -> pd.DataFrame:
    """The published list: best projection first, cut at the publish depth."""
    out = out.sort_values("proj", ascending=False)
    return out[out.proj >= PUBLISH_MIN_PROJ.get(pos, 0.0)].head(PUBLISH_DEPTH[pos])


def cmd_week():
    """Wilson's board for an in-season week: python -m dd.cli week 2

    Uses dd/inseason.py, which is a different model from the one behind week
    one: trained on weeks 2 through 18 rather than on week ones, and fed this
    season's usage as well as last season's.
    """
    from . import benchmark, ingest, inseason
    week = int(sys.argv[2]) if len(sys.argv) > 2 else 2
    # The lines move all week. A rebuild for an injury on Friday once kept
    # Wednesday's, so Jalen Hurts being ruled out never reached Philadelphia's
    # implied total. Every run takes the current schedule and lines first.
    try:
        ingest.fetch("schedules", refresh=True)
        print("  betting lines refreshed")
    except Exception as exc:
        print(f"  ! could not refresh the betting lines ({exc}); using the cached schedule")
    lists = inseason.predict_week(TARGET_SEASON, week)
    # Consensus is not a feature of this model and never will be: a model
    # handed the market's answer learns to repeat it. It rides along as a
    # reported column so the boards can be compared, and so the site has
    # something to put in the vibes column on a week MC has not ranked yet.
    cons = benchmark.weekly_consensus(TARGET_SEASON, week)
    if len(cons):
        print(f"  consensus as scraped {cons.scraped.max()}")
        cons = cons[["player_id", "consensus_rank"]]
    outdir = OUTPUTS / str(TARGET_SEASON) / f"week-{week:02d}"
    outdir.mkdir(parents=True, exist_ok=True)
    keep = ["rank_data", "player_id", "player_name", "team", "opponent", "is_home",
            "proj", "floor_q20", "median_q50", "ceiling_q90", "p_top12",
            "consensus_rank", "depth_rank", "expected_targets", "expected_carries",
            "expected_rz_targets", "expected_gl_carries", "expected_pass_att",
            "expected_pass_yards", "target_share_eb", "snap_share_eb",
            "sd_games", "sd_targets", "sd_carries", "sd_attempts",
            "sd_snap_share", "sd_target_share", "sd_carry_share",
            # Plain season averages, for the notes only (see target_rows).
            "avg_targets", "avg_carries", "avg_attempts", "avg_snap_share",
            "avg_target_share", "avg_carry_share",
            # Running backs' points a game played this season (inseason.PPG).
            "sd_ppg_recent",
            "b_targets", "b_carries", "b_attempts", "b_snap_share",
            "b_target_share", "b_carry_share",
            # The prior half of each blend, so a note can tell a man with no
            # last season from one whose last season happens to match his week.
            "carries_per_game", "targets_per_game", "attempts_per_game",
            "implied_team_total",
            "opp_prev_def_epa_pass", "opp_prev_def_epa_rush",
            "off_continuity", "hc_continuity", "hc_change", "changed_team",
            "is_rookie", "is_out", "is_questionable", "practice_status", "learner",
            # Set when model/data/role.csv priced him on another role.
            "role_basis", "role_from", "role_weight", "role_absent",
            "role_starts", "role_start_att", "role_start_car", "role_lambda",
            "weather_adj", "weather_desc"]
    # Sleeper's ruled-out list (IR, Out, Doubtful and the rest, less anyone in
    # returning.csv). The model prices every rostered man as if he plays, so
    # without this Puka Nacua on IR sat third among receivers in the raw file.
    # They are flagged in the pool, not zeroed: the site reads the pool and
    # needs a scratch's projection to tell his teammates his work is open.
    from .heirs import bare, ruled_out
    gone = ruled_out(TARGET_SEASON, week)
    gone = set(zip(gone.key, gone.team))
    for (pos, scoring), df in lists.items():
        if len(cons):
            df = df.merge(cons, on="player_id", how="left")
        cols = [c for c in keep if c in df.columns]
        out = df[cols].round(3)
        out["ruled_out"] = [int((bare(n), t) in gone)
                            for n, t in zip(out.player_name, out.team)]
        path = outdir / f"{pos.lower()}_{scoring}.csv"
        pub = published(out[out.ruled_out.eq(0)], pos).copy()
        pub["rank_data"] = range(1, len(pub) + 1)
        pub.to_csv(path, index=False)
        out.to_csv(outdir / f"{pos.lower()}_{scoring}_pool.csv", index=False)
        print(f"  wrote {path.relative_to(OUTPUTS.parent)}  "
              f"({len(pub)} players, {len(out)} in the pool, "
              f"{int(out.ruled_out.sum())} ruled out)")

    # Players who may be back and that the board likely underprices. Listed
    # for a human decision; see dd/returners.py for why it is not automatic.
    from . import returners
    r = returners.check(TARGET_SEASON, week)
    r.to_csv(outdir / "returners.csv", index=False)
    print(f"  returners to review ({len(r)}): wrote {(outdir / 'returners.csv').relative_to(OUTPUTS.parent)}")


def cmd_skeleton():
    sk = pc.write_overlay_skeleton()
    print(f"wrote {pc.OVERLAY} ({len(sk)} team-seasons)")


COMMANDS = {"ingest": cmd_ingest, "panel": cmd_panel, "backtest": cmd_backtest,
            "carryover": cmd_carryover, "predict": cmd_predict, "week": cmd_week,
            "skeleton": cmd_skeleton}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        print(__doc__)
        sys.exit(1)
    COMMANDS[sys.argv[1]]()
