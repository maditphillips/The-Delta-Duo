"""The week 2 onward model: what this season has shown, weighted against last.

The week 1 model is a preseason model. Every feature in it is last year plus
whatever the offseason changed, because that is genuinely all anyone knows in
early September. From week 2 the question is different, and so is the data: a
player has games on this roster, in this scheme, with this depth chart in front
of him. Most of the preseason features are superseded by better versions of
themselves.

The decisive difference is not the features though, it is the training set. The
week 1 model sees one week per season, about nine thousand rows once filtered,
and that starvation has already bitten once: a conclusion drawn from it about
which players the buy/sell model could call turned out to be an artifact of
having too few rows. From week 2 there are seventeen weeks a season to learn
from.

Two things this module refuses to do. It never looks at the week it is
predicting, only at weeks strictly before it, which is enforced in `to_date`
by shifting before the expanding mean rather than after. And it carries no
consensus feature: a model that is handed the market's answer learns to repeat
it, and the gap between our board and the market is the entire point.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from . import ingest
from .config import CACHE

# What a player was given, and what he did with it. The two halves are
# shrunk towards last season at different rates: a role establishes itself
# quickly and efficiency does not, so one week of touches means far more than
# one week of yards per touch.
ROLE = ["targets", "carries", "attempts", "snap_share",
        "target_share", "carry_share", "rz_targets", "rz_carries"]
# Half-life, in games, of the weight on each past game in a season-to-date
# role number (to_date). Tested at 2 and 4; 2 ranked the whole list best.
ROLE_HALFLIFE = 2.0
EFFICIENCY = ["yards_per_target", "yards_per_carry", "yards_per_attempt",
              "td_rate", "catch_rate"]

TEAM = ["team_plays", "team_pass_rate", "team_sec_per_play",
        "team_rz_trips", "team_points"]

# The first season the in-season half of the panel covers. Earlier seasons sit
# in the panel with every sd_ column blank, because build() starts here, and
# they are a quarter of the rows. Training on them taught the model to lean on
# preseason features for a fifth of its evidence, and it cost real accuracy:
# excluding them is worth +0.053 Spearman at running back, +0.033 at receiver.
# Worse, any column that happened to be blank before this season let a booster
# split those rows off and looked like a feature that worked. That is how the
# matchup layer first appeared to help. Nothing should train on the panel
# without going through usable().
FIRST_IN_SEASON = 2019


# A player who takes offensive snaps and never touches the ball has no row in
# the weekly stats file, so the game used to vanish from his season-to-date
# numbers instead of counting as the zero it was. Pierre Strong played 12% of
# Green Bay's snaps in week 7 with no carries or targets once Josh Jacobs was
# back; his projection kept reading weeks 5 and 6, when he was the lead back.
# A man on that week's injury report is left out (ZERO_TOUCH_REPORT_LAG adds
# the following week's report too), since a quiet game may be an injury.
ZERO_TOUCH_GAMES = False
ZERO_TOUCH_REPORT_LAG = 0


def _zero_touch_rows(s: pd.DataFrame, sn: pd.DataFrame, seasons) -> pd.DataFrame:
    """Zero-stat rows for skill players who logged snaps but no stats."""
    played = sn[(pd.to_numeric(sn.offense_snaps, errors="coerce").fillna(0) > 0)
                & sn.position.isin(["QB", "RB", "WR", "TE", "FB"])]
    played = played.drop_duplicates(["season", "week", "gsis_id"])
    have = set(zip(s.season, s.week, s.player_id))
    miss = played[[k not in have for k in zip(played.season, played.week, played.gsis_id)]]
    inj = ingest.load("injuries", seasons)
    if len(inj):
        rep = set(zip(inj.season, inj.week, inj.gsis_id))
        lags = range(ZERO_TOUCH_REPORT_LAG + 1)
        miss = miss[[not any((a, b + k, c) in rep for k in lags)
                     for a, b, c in zip(miss.season, miss.week, miss.gsis_id)]]
    names = s.sort_values(["season", "week"]).drop_duplicates("player_id", keep="last") \
        .set_index("player_id").player_name
    z = pd.DataFrame({"player_id": miss.gsis_id.to_numpy(), "season": miss.season.to_numpy(),
                      "week": miss.week.to_numpy(), "team": miss.team.to_numpy(),
                      "opponent_team": miss.opponent.to_numpy(),
                      "position": miss.position.replace({"FB": "RB"}).to_numpy()})
    z["player_name"] = z.player_id.map(names).fillna(pd.Series(miss.player.to_numpy()))
    for c in s.columns:
        if c not in z.columns:
            z[c] = 0.0
    return z[s.columns]


def _weekly(seasons) -> pd.DataFrame:
    """One row per player-week: the raw counting stats, plus his team's."""
    s = ingest.load("stats_player", seasons)
    s = s[s.season_type.eq("REG")] if "season_type" in s else s
    keep = ["player_id", "player_name", "position", "season", "week", "team",
            "opponent_team", "targets", "receptions", "receiving_yards",
            "receiving_tds", "carries", "rushing_yards", "rushing_tds",
            "attempts", "completions", "passing_yards", "passing_tds",
            # nflverse calls it passing_interceptions. Asking for
            # "interceptions" matched nothing and the keep filter dropped it
            # silently, so the panel carried no interceptions at all. The model
            # never read them, but anything scoring a quarterback off this
            # frame was handing him back two points a pick.
            "passing_interceptions"]
    s = s[[c for c in keep if c in s.columns]].copy()
    for c in s.columns:
        if c not in ("player_id", "player_name", "position", "team",
                     "opponent_team", "season", "week"):
            s[c] = pd.to_numeric(s[c], errors="coerce").fillna(0.0)

    # Snap counts key on Pro Football Reference ids and the weekly stats key on
    # GSIS, and the names cannot bridge them: the stats file writes "T.Brady"
    # where the snap file writes "Tom Brady". The players release carries both
    # ids, and that join lands 99.8% of snap rows.
    snaps = ingest.load("snap_counts", seasons)
    if len(snaps):
        bridge = (ingest.load("players")[["gsis_id", "pfr_id"]]
                  .dropna().drop_duplicates("pfr_id"))
        sn = snaps.merge(bridge, left_on="pfr_player_id", right_on="pfr_id", how="inner")
        if ZERO_TOUCH_GAMES:
            s = pd.concat([s, _zero_touch_rows(s, sn, seasons)], ignore_index=True)
        sn = sn.groupby(["season", "week", "gsis_id"], as_index=False).agg(
            off_snaps=("offense_snaps", "sum"), off_pct=("offense_pct", "max"))
        s = s.merge(sn.rename(columns={"gsis_id": "player_id"}),
                    on=["season", "week", "player_id"], how="left")
    s["snap_share"] = pd.to_numeric(s.get("off_pct"), errors="coerce")
    if s.snap_share.max() and s.snap_share.max() > 1.5:
        s["snap_share"] = s.snap_share / 100.0

    # Team totals for the same week, so a share can be taken.
    tm = s.groupby(["season", "week", "team"], as_index=False).agg(
        tm_targets=("targets", "sum"), tm_carries=("carries", "sum"),
        tm_pass_att=("attempts", "sum"))
    s = s.merge(tm, on=["season", "week", "team"], how="left")
    s["target_share"] = s.targets / s.tm_targets.replace(0, np.nan)
    s["carry_share"] = s.carries / s.tm_carries.replace(0, np.nan)
    s["yards_per_target"] = s.receiving_yards / s.targets.replace(0, np.nan)
    s["yards_per_carry"] = s.rushing_yards / s.carries.replace(0, np.nan)
    s["yards_per_attempt"] = s.passing_yards / s.attempts.replace(0, np.nan)
    s["catch_rate"] = s.receptions / s.targets.replace(0, np.nan)
    touches = (s.targets + s.carries + s.attempts).replace(0, np.nan)
    s["td_rate"] = (s.receiving_tds + s.rushing_tds + s.passing_tds) / touches
    # Red zone is not in the weekly file; approximated from scoring volume,
    # which is the honest limit of what this source carries.
    s["rz_targets"] = s.receiving_tds
    s["rz_carries"] = s.rushing_tds
    return s


def to_date(w: pd.DataFrame) -> pd.DataFrame:
    """This season so far, counted only up to the week before.

    The shift comes before the expanding mean, not after. Reversed, every row
    would carry the week it is trying to predict and the backtest would look
    superb and mean nothing.
    """
    w = w.sort_values(["player_id", "season", "week"]).copy()
    g = w.groupby(["player_id", "season"], sort=False)
    for c in ROLE:
        if c in w.columns:
            # Recent games count for more: each game's weight halves every
            # ROLE_HALFLIFE games. Backtested 2022-2025 against the equal-
            # weight mean: whole-list Spearman 0.8179 -> 0.8199, better in 14
            # of 16 position-seasons and level in the other two (RB gains in
            # all four, QB about even). Roles move during a season (Keaton
            # Mitchell went 4, 5, 8, 10 carries) and the flat mean let his
            # first two weeks count as much as his last two.
            w[f"sd_{c}"] = g[c].transform(
                lambda x: x.ewm(halflife=ROLE_HALFLIFE, ignore_na=True).mean().shift(1))
    for c in EFFICIENCY:
        if c in w.columns:
            w[f"sd_{c}"] = g[c].transform(lambda x: x.shift(1).expanding().mean())
    w["sd_games"] = g.cumcount()
    w["sd_ppg"] = g.fantasy_points.transform(lambda x: x.shift(1).expanding().mean()) \
        if "fantasy_points" in w.columns else np.nan
    return w


def team_to_date(w: pd.DataFrame) -> pd.DataFrame:
    """The offence around him, same rule: strictly before this week."""
    tm = w.groupby(["season", "week", "team"], as_index=False).agg(
        team_plays=("tm_targets", "sum"), team_pass_att=("tm_pass_att", "max"),
        team_rush_att=("tm_carries", "max"),
        team_pass_td=("passing_tds", "sum"), team_rush_td=("rushing_tds", "sum"),
        team_rec_td=("receiving_tds", "sum"))
    tm["team_plays"] = tm.team_pass_att + tm.team_rush_att
    tm["team_pass_rate"] = tm.team_pass_att / tm.team_plays.replace(0, np.nan)
    tm["team_tds"] = tm.team_rush_td + tm.team_rec_td
    tm = tm.sort_values(["team", "season", "week"])
    g = tm.groupby(["team", "season"], sort=False)
    for c in ["team_plays", "team_pass_rate", "team_tds"]:
        tm[f"sd_{c}"] = g[c].transform(lambda x: x.shift(1).expanding().mean())
    tm["sd_team_games"] = g.cumcount()
    keep = ["season", "week", "team", "sd_team_plays", "sd_team_pass_rate",
            "sd_team_tds", "sd_team_games"]
    return tm[keep]


def build(seasons=range(2019, 2027), refresh: bool = False) -> pd.DataFrame:
    """The in-season half of the panel, cached."""
    path = CACHE / "inseason.parquet"
    if path.exists() and not refresh:
        return pd.read_parquet(path)
    w = _weekly(seasons)
    w = to_date(w)
    w = w.merge(team_to_date(w), on=["season", "week", "team"], how="left")
    w.to_parquet(path)
    return w


# Each in-season feature and the prior-season feature it is shrunk towards.
# The pairing matters more than the list: a blend is only meaningful between
# two measurements of the same thing.
PAIRS = {
    # role
    "targets": ("sd_targets", "targets_per_game", "role"),
    "carries": ("sd_carries", "carries_per_game", "role"),
    "attempts": ("sd_attempts", "attempts_per_game", "role"),
    "snap_share": ("sd_snap_share", "snap_share_eb", "role"),
    "target_share": ("sd_target_share", "target_share_eb", "role"),
    "carry_share": ("sd_carry_share", "rush_share_eb", "role"),
    # efficiency
    "yards_per_target": ("sd_yards_per_target", "yards_per_target_eb", "eff"),
    "yards_per_carry": ("sd_yards_per_carry", "yards_per_carry_eb", "eff"),
    "yards_per_attempt": ("sd_yards_per_attempt", "ypa_eb", "eff"),
    "catch_rate": ("sd_catch_rate", "catch_rate_eb", "eff"),
}

TEAM_PAIRS = {
    "team_plays": ("sd_team_plays", "team_prev_plays_per_game"),
    "team_pass_rate": ("sd_team_pass_rate", "team_prev_neutral_pass_rate"),
}


PANEL = CACHE / "inseason_panel.parquet"


def training_panel(seasons=range(2017, 2026), refresh: bool = False) -> pd.DataFrame:
    """The in-season model's training set: every week of every season, posed
    with the preseason features, plus each player's season-to-date usage
    BEFORE that week.

    This file was once built by hand and only ever lived in the cache, and the
    day the container was reclaimed there was no way to make another. It is
    built here now, from the all-weeks panel and build(), and cached.
    """
    if PANEL.exists() and not refresh:
        return pd.read_parquet(PANEL)
    from .pipeline import build_panel
    base = build_panel(seasons, refresh=refresh, weeks=range(1, 19),
                       path="panel_allweeks.parquet")
    ins = build()
    sd = [c for c in ins.columns if c.startswith("sd_")]
    keys = ["season", "week", "player_id"]
    panel = base.drop(columns=[c for c in sd if c in base.columns]).merge(
        ins[keys + sd].drop_duplicates(keys), on=keys, how="left")
    panel.to_parquet(PANEL)
    print(f"  in-season panel: {len(panel)} rows, seasons {panel.season.min()}-{panel.season.max()}")
    return panel


def usable(panel: pd.DataFrame) -> pd.DataFrame:
    """The rows that actually carry this-season evidence."""
    return panel[panel.season >= FIRST_IN_SEASON]


def blend(df: pd.DataFrame, k_role, k_eff: float,
          k_team: float | None = None) -> pd.DataFrame:
    """Weigh this season against last, by how much of this season there is.

    A straight average would treat one game like sixteen. This is the standard
    shrinkage: n games of evidence against k games of prior, so the in-season
    number takes over gradually and at a rate that differs by what is being
    measured. A role is visible almost immediately, which is a small k; yards
    a carry is mostly noise for a long time, which is a large one. The two k's
    are fitted rather than asserted.
    """
    out = df.copy()
    n = out.get("sd_games", pd.Series(0.0, index=out.index)).fillna(0.0)
    # k_role is one number, or a dict by position with a "default" (K_ROLE_POS,
    # what the live board and its training use). The team blends below take
    # the default: they describe the offence, not one position.
    k_team_default = k_role
    if isinstance(k_role, dict):
        k_team_default = k_role["default"]
        pos = out["position"] if "position" in out else pd.Series(None, index=out.index)
        k_role = pos.map(lambda p: k_role.get(p, k_role["default"])).astype(float).to_numpy()
    for name, (sd, prior, kind) in PAIRS.items():
        if sd not in out or prior not in out:
            continue
        k = k_role if kind == "role" else k_eff
        cur, old = out[sd], out[prior]
        out[f"b_{name}"] = np.where(
            cur.isna(), old,
            np.where(old.isna(), cur, (n * cur + k * old) / (n + k)))
    kt = k_team if k_team is not None else k_team_default
    nt = out.get("sd_team_games", pd.Series(0.0, index=out.index)).fillna(0.0)
    for name, (sd, prior) in TEAM_PAIRS.items():
        if sd not in out or prior not in out:
            continue
        cur, old = out[sd], out[prior]
        out[f"b_{name}"] = np.where(
            cur.isna(), old,
            np.where(old.isna(), cur, (nt * cur + kt * old) / (nt + kt)))
    return out


# What the week 2 model looks at. The blended pair for each usage measure,
# this season's sample size so the model knows how much to trust it, the
# matchup, and the team around him. No consensus anywhere.
def feature_list(position: str) -> list[str]:
    blended = [f"b_{k}" for k in PAIRS] + [f"b_{k}" for k in TEAM_PAIRS]
    context = ["sd_games", "sd_team_games", "week",
               "implied_team_total", "team_spread", "total_line", "is_home",
               "is_dome", "rest", "div_game",
               "opp_prev_def_epa_pass", "opp_prev_def_epa_rush",
               "opp_prev_def_success_rate", "opp_prev_def_plays_per_game",
               "depth_rank", "is_rookie", "changed_team", "age", "years_exp"]
    return blended + context


def training_frame(panel: pd.DataFrame, position: str, k_role: float,
                   k_eff: float) -> pd.DataFrame:
    from .features import rankable
    d = rankable(usable(panel), position)
    return blend(d, k_role, k_eff)


def _fast_eval(d: pd.DataFrame, feats: list[str], target: str,
               seasons) -> float:
    """One booster, for searching k and ablating groups.

    This was a ridge fed median-filled NaNs, and it was the wrong instrument.
    Most of the panel has no in-season history at all in any given week, and
    filling those blanks with the median tells the model a man who has not
    played is an average one. The ridge scored 0.62 where the shipped model
    scores 0.84, so every conclusion drawn from it was drawn about a different
    model. A booster that reads a blank as a blank scores what the real thing
    scores, which is the whole point of a search harness.
    """
    from scipy.stats import spearmanr
    from sklearn.ensemble import HistGradientBoostingRegressor
    cols = [c for c in feats if c in d.columns]
    out = []
    for s in seasons:
        tr, te = d[d.season < s], d[d.season == s]
        if len(tr) < 500 or len(te) < 200:
            continue
        m = HistGradientBoostingRegressor(max_depth=4, learning_rate=0.05,
                                          max_iter=300, l2_regularization=1.0,
                                          random_state=0)
        m.fit(tr[cols], tr[target])
        # Scored within each week, because that is how a weekly list is used.
        p = pd.Series(m.predict(te[cols]), index=te.index)
        rho = te.assign(p=p).groupby("week").apply(
            lambda g: spearmanr(g.p, g[target]).statistic if len(g) > 5 else np.nan)
        out.append(rho.mean())
    return float(np.nanmean(out)) if out else np.nan


def search_k(panel: pd.DataFrame, position: str, scoring_col: str,
             seasons, k_roles=(1, 2, 4, 8, 16), k_effs=(4, 8, 16, 32, 64)):
    """How many games of prior each half of the game is worth."""
    from .features import rankable
    base = rankable(usable(panel), position)
    feats = feature_list(position)
    rows = []
    for kr in k_roles:
        for ke in k_effs:
            d = blend(base, kr, ke)
            rows.append({"k_role": kr, "k_eff": ke,
                         "rho": _fast_eval(d, feats, scoring_col, seasons)})
    return pd.DataFrame(rows).sort_values("rho", ascending=False)


# What the k search settled. Role blends after a single game of prior, which
# is to say this season takes over almost at once. Efficiency does not blend
# at all: across every position, ignoring this season's yards a touch scored
# as well as any finite weight, so it stays on last season where the sample is
# large enough to mean something.
K_ROLE, K_EFF = 1.0, np.inf

# Receivers lean on last season more: three games of it, not one. Backtested
# 2022-2025 with the real model and only this changed, together with the
# running back points feature below: receivers' startable list +1.35 in weeks
# 2-8 and +0.40 in weeks 9-18, old depth +0.47 and +0.24. A receiver's target
# share over a few games is noisier than a back's carry share, and last
# season steadies it. Every other position stays at one game.
K_ROLE_POS = {"default": K_ROLE, "WR": 3.0}

# Running backs also read what they have scored this season: PPR points a game
# played (a game with a stats line), recent games counting more (half-life 3),
# before the week. The model otherwise sees only usage, so a back turning his
# touches into points, or not, was invisible to it. Backtested with the
# receiver change above: running backs' startable list +0.84 in weeks 2-8 and
# +0.42 in weeks 9-18, better on old depth and the whole list too. It did not
# help quarterbacks, receivers or tight ends.
PPG_POS = ("RB",)
PPG_HALFLIFE = 3.0
PPG = "sd_ppg_recent"

GROUPS = {
    "in-season role": [f"b_{k}" for k, v in PAIRS.items() if v[2] == "role"] + ["sd_games"],
    "efficiency": [f"b_{k}" for k, v in PAIRS.items() if v[2] == "eff"],
    "team": [f"b_{k}" for k in TEAM_PAIRS] + ["sd_team_games"],
    "vegas": ["implied_team_total", "team_spread", "total_line"],
    "opponent": [c for c in ["opp_prev_def_epa_pass", "opp_prev_def_epa_rush",
                             "opp_prev_def_success_rate", "opp_prev_def_plays_per_game"]],
    "situation": ["is_home", "is_dome", "rest", "div_game", "week"],
    "player": ["depth_rank", "is_rookie", "changed_team", "age", "years_exp"],
}


def ablate(panel: pd.DataFrame, position: str, scoring_col: str, seasons):
    """Drop each group in turn and see what the list loses without it."""
    from .features import rankable
    d = blend(rankable(usable(panel), position), K_ROLE_POS, K_EFF)
    full = feature_list(position)
    base = _fast_eval(d, full, scoring_col, seasons)
    rows = [{"group": "(everything)", "n_feats": len(full), "rho": base, "delta": 0.0}]
    for name, cols in GROUPS.items():
        keep = [c for c in full if c not in cols]
        r = _fast_eval(d, keep, scoring_col, seasons)
        rows.append({"group": f"without {name}", "n_feats": len(keep),
                     "rho": r, "delta": r - base})
    return pd.DataFrame(rows)


# Efficiency and opponent defence are dropped. Both cost nothing in ablation
# at any position, and together they cost nothing either: 23 features score
# what 31 did. Opponent is the more surprising of the two, and it echoes what
# the preseason model found about scheme, that a defence measured last year
# says very little about one week this year.
DROP = set(GROUPS["efficiency"]) | set(GROUPS["opponent"])


# The matchup layer in dd/defense.py is built, measured and not used. What a
# defence has given up so far, opponent-adjusted and shrunk towards last
# season, adds nothing at any position: between -0.002 and +0.003 Spearman,
# and negative at three of the four. The test that settles it is the
# permutation one. Join every player to a real defence from the same week
# chosen at random instead of the one he actually faced, and the model scores
# exactly what it scores with the right defence. There is no matchup signal
# being used because at one to a few games of evidence there is none to use.
# It stays behind a flag rather than being deleted, because the measurement is
# worth keeping and the answer may change with a better opponent adjustment.
def features_final(position: str, matchup: bool = False) -> list[str]:
    f = [c for c in feature_list(position) if c not in DROP]
    if matchup:
        from .defense import MATCHUP
        f = f + [c for c in MATCHUP if c not in f]
    return f


def backtest(panel: pd.DataFrame, seasons=range(2022, 2026), verbose: bool = True):
    """The real model against the two things anyone actually does in-season:
    rank by what a man has averaged so far, or by what he averaged last year."""
    from scipy.stats import spearmanr
    from .features import rankable
    from .model import PositionModel
    panel = usable(panel)
    rows = []
    for pos, col in [("QB", "actual_qb_4pt"), ("RB", "actual_ppr"),
                     ("WR", "actual_ppr"), ("TE", "actual_ppr")]:
        d = blend(rankable(panel, pos), K_ROLE_POS, K_EFF).sort_values(
            ["player_id", "season", "week"])
        g = d.groupby(["player_id", "season"], sort=False)[col]
        d["sd_ppg"] = g.transform(lambda x: x.shift(1).expanding().mean())
        feats = features_final(pos)
        for s in seasons:
            tr, te = d[d.season < s], d[d.season == s]
            if len(tr) < 500 or len(te) < 200:
                continue
            m = PositionModel(pos, "ppr", features=feats)
            m.fit(tr.assign(**{f"actual_{m.scoring}": tr[col]}))
            te = te.copy()
            te["pred"] = m.predict(te)["proj"].to_numpy()
            for name, series in (("model", te.pred),
                                 ("season to date ppg", te.sd_ppg),
                                 ("last season ppg", te.get("ppg_ppr"))):
                if series is None:
                    continue
                # spearmanr returns NaN if either input carries one, and the
                # prior-season column is empty for a fifth of rows, so the
                # comparison has to drop them rather than inherit the NaN.
                t = te.assign(p=series).dropna(subset=["p", col])
                rho = t.groupby("week").apply(
                    lambda x: spearmanr(x.p, x[col]).statistic if len(x) > 5 else np.nan)
                rows.append({"position": pos, "season": s, "source": name,
                             "rho": rho.mean()})
    r = pd.DataFrame(rows)
    if verbose:
        print(r.pivot_table(index="position", columns="source", values="rho").round(4).to_string())
    return r


# Games a player left hurt early, struck from his season by hand. A stats row
# with three snaps and no touches reads as a game played at zero and drags the
# role down for weeks: Jonah Coleman's ankle in week 1 had him at 9.1 carries
# when his healthy games say 10.5. model/data/excluded_games.csv names them.
EXCLUDED = Path(__file__).resolve().parent.parent / "data" / "excluded_games.csv"


def drop_excluded_games(prior: pd.DataFrame, season: int) -> pd.DataFrame:
    if not EXCLUDED.exists():
        return prior
    x = pd.read_csv(EXCLUDED)
    x = x[x.season == season]
    if x.empty:
        return prior
    # Names as the weekly stats file writes them (J.Coleman), with the team.
    drop = set(zip(x.player, x.team, x.week))
    keep = [k not in drop for k in zip(prior.player_name, prior.team, prior.week)]
    gone = len(prior) - sum(keep)
    if gone:
        print(f"  excluded {gone} game(s) a player left hurt: " + ", ".join(f"{n} ({t}) week {w}" for n, t, w in sorted(drop)))
    return prior[keep]


QB_RELIEF_SNAPS = 0.5


def drop_relief_games(prior: pd.DataFrame) -> pd.DataFrame:
    """A quarterback who started his team's last game is priced as a starter:
    his earlier games under half the snaps (relief appearances, or games he
    left early) are dropped. Fernando Mendoza's 8 attempts in relief in week 5
    held his first start's 29 attempts down to 20 a game and sent him through
    the backup-fill-in pricing, at 14% of a starter's workload, as Las Vegas'
    starter."""
    qb = prior[prior.position.eq("QB")]
    if qb.empty:
        return prior
    last = qb.groupby("team").week.transform("max")
    starters = set(qb.loc[qb.week.eq(last) & qb.snap_share.fillna(0).ge(QB_RELIEF_SNAPS), "player_id"])
    drop = (prior.position.eq("QB") & prior.player_id.isin(starters)
            & prior.snap_share.fillna(0).lt(QB_RELIEF_SNAPS))
    if drop.any():
        print(f"  dropped {int(drop.sum())} relief game(s) for quarterbacks who started their team's last game: "
              + ", ".join(f"{n} week {w}" for n, w in prior.loc[drop, ["player_name", "week"]].itertuples(index=False)))
    return prior[~drop]


def target_rows(season: int, week: int) -> pd.DataFrame:
    """The board to be predicted, with this season's weeks so far attached.

    dataset.build_rows deliberately withholds weeks 1..W-1 of the current
    season, because the preseason model poses every week as the week-1 problem.
    This model is the opposite: those weeks are the whole point, so they are
    joined back on here.
    """
    from . import dataset
    rows = dataset.build_rows(season, week=week)
    ins = build()
    sd = [c for c in ins.columns if c.startswith("sd_")]
    prior = ins[(ins.season == season) & (ins.week < week)]
    prior = drop_excluded_games(prior, season)
    prior = drop_relief_games(prior)
    if prior.empty:
        raise SystemExit(f"no {season} weeks before {week} to learn from")
    # Averaged over the weeks played, not lifted off the last row.
    #
    # to_date gives every row the state *before* it, which is what a training
    # row needs and exactly wrong here: the week 1 row carries "before week 1",
    # which is nothing at all. Predicting week 2 needs the state after week 1,
    # so the same means are taken again at the boundary.
    raw = [c.removeprefix("sd_") for c in sd
           if c.removeprefix("sd_") in prior.columns]
    latest = prior.groupby("player_id")[raw].mean()
    # Role numbers take the same recency weighting as to_date gives training
    # rows. Without this the live board read a plain season average while the
    # model was fitted on the weighted one: Germie Bernard's 9, 12 and 5
    # targets on 92% of the snaps counted no more than his 1 and 2 on 27-40%.
    role = [c for c in ROLE if c in raw]
    # The plain season average, kept for the notes alone: what a reader means
    # by "he has averaged". The model reads the weighted sd_ numbers, never
    # these, and quoting the weighted ones as an average made every note's
    # "projected" and "averaged" read as the same number twice.
    avg = latest[role].add_prefix("avg_")
    prior = prior.sort_values(["player_id", "week"])
    latest[role] = prior.groupby("player_id")[role].agg(
        lambda x: x.ewm(halflife=ROLE_HALFLIFE, ignore_na=True).mean().iloc[-1])
    latest.columns = [f"sd_{c}" for c in latest.columns]
    latest["sd_games"] = prior.groupby("player_id").week.count()
    latest = latest.join(avg)
    # The offence around him, rebuilt at the boundary for the same reason the
    # player's own role is. The panel carries sd_team_plays as the state BEFORE
    # each week, so lifting it off the week-1 row returns nothing, and every
    # team fell back to last season: b_team_plays and b_team_pass_rate were
    # null on all 920 rows and carried no in-season information at all.
    # Rebuilt from the per-week team totals, which the panel does carry.
    tmw = prior.groupby(["team", "week"], as_index=False).agg(
        pass_att=("tm_pass_att", "max"), rush_att=("tm_carries", "max"))
    tmw["plays"] = tmw.pass_att + tmw.rush_att
    tmw["pass_rate"] = tmw.pass_att / tmw.plays.replace(0, np.nan)
    tm = tmw.groupby("team", as_index=False).agg(
        sd_team_plays=("plays", "mean"), sd_team_pass_rate=("pass_rate", "mean"),
        sd_team_games=("week", "nunique")).set_index("team")
    rows = rows.merge(latest.reset_index(), on="player_id", how="left")
    return rows.merge(tm.reset_index(), on="team", how="left")


# Men who missed last week and are back this one.
#
# The hurdle multiplies E[points if he plays] by P(he plays), and the
# classifier has learned that a blank in-season row means he does not play.
# It is nearly perfect about it: every back who missed week 1 came out between
# 0.0000 and 0.0008, against a mean of 0.82 for everyone who played. That is
# right for a man still injured and badly wrong for one who is back, and the
# model has no way to tell them apart because the injury feed it would need is
# empty this season. TreVeyon Henderson was worth 10.66 points if he played
# and shipped at 0.007.
#
# Naming a player here asserts that he plays, and the published row becomes
# his conditional one: the projection, the tails and the top-12 odds all stop
# being multiplied by a probability we know to be wrong.
RETURNING = Path(__file__).resolve().parent.parent / "data" / "returning.csv"


# Off. Pricing questionable players at 100% made a cleared tag LOWER a man's
# projection: Saquon Barkley read 11.1 while questionable and 9.2 the day the
# tag came off, when the playing-time model took over again. Questionable
# players stay on the board, priced by the playing-time model like everyone
# else, so a tag lowers a projection and clearing it raises it.
ASSUME_QUESTIONABLE_PLAY = False


def questionable(te: pd.DataFrame) -> set[str]:
    names = set(te.player_name[te.get("is_questionable", pd.Series(0, index=te.index)).eq(1)])
    try:
        from .heirs import TEAM_FIX, bare
        from .rebound import _players
        sl = _players()
        sl = sl[sl.injury_status.eq("Questionable")]
        q = set(zip(sl.player.map(bare), sl.team.replace(TEAM_FIX)))
        names |= {n for n, t in zip(te.player_name, te.team) if (bare(n), t) in q}
    except Exception as exc:
        print(f"  ! Sleeper questionable list unavailable ({exc}); official report only")
    return names


def returning(season: int, week: int, position: str) -> set[str]:
    if not RETURNING.exists():
        return set()
    r = pd.read_csv(RETURNING)
    r = r[(r.season == season) & (r.week == week)
          & (r.position.str.upper() == position.upper())]
    return set(r.player)


# A player whose role this season is not the one he is about to play. The
# blend weighs this season's games over last season's, which is right for
# nearly everyone and wrong for a backup whose starters are hurt: Oronde
# Gadsden played 18% of the snaps behind David Njoku and Charlie Kolar, both
# of whom are now out, and two games in that job outweighed a 2025 in which he
# was the starter. A row here prices him on last season's role instead, and
# at the depth chart slot he now holds. Like returning.csv it is an explicit,
# dated assertion rather than an edited number, and it lasts one week.
ROLE_FILE = Path(__file__).resolve().parent.parent / "data" / "role.csv"


# What the next man up has inherited when the starter at his position sat,
# measured in dd/absence.py over 2019-2025 (first missed game, starter only):
# the share of the starter's per-game carries, targets and snap share that
# went to the highest-usage teammate behind him.
INHERIT = {
    "RB": [("b_carries", "sd_carries", 0.45), ("b_targets", "sd_targets", 0.37),
           ("b_snap_share", "sd_snap_share", 0.41)],
    "TE": [("b_targets", "sd_targets", 0.33), ("b_snap_share", "sd_snap_share", 0.33)],
    "WR": [("b_targets", "sd_targets", 0.14), ("b_snap_share", "sd_snap_share", 0.04)],
}


# A committee's share: everything the backups took between them, next man and
# the rest of the room together (same source as INHERIT).
SPLIT = {
    "RB": [("b_carries", "sd_carries", 0.71), ("b_targets", "sd_targets", 0.70),
           ("b_snap_share", "sd_snap_share", 0.73)],
    "TE": [("b_targets", "sd_targets", 0.57), ("b_snap_share", "sd_snap_share", 0.65)],
    "WR": [("b_targets", "sd_targets", 0.72), ("b_snap_share", "sd_snap_share", 0.76)],
}


# dd/absence.py, 2019-2025, same-position rooms: the share of an absent
# man's per-game work taken by the next man below him and by the rest of the
# room, by position and by whether he was the starter (top of the room by
# snaps) or a backup.
_C, _T, _S = "b_carries", "b_targets", "b_snap_share"
NEXT = {("RB", "starter"): [(_C, "sd_carries", .45), (_T, "sd_targets", .37), (_S, "sd_snap_share", .41)],
        ("RB", "no2"):     [(_C, "sd_carries", .21), (_T, "sd_targets", .28), (_S, "sd_snap_share", .22)],
        ("TE", "starter"): [(_T, "sd_targets", .33), (_S, "sd_snap_share", .33)],
        ("TE", "no2"):     [(_T, "sd_targets", .19), (_S, "sd_snap_share", .26)],
        ("WR", "starter"): [(_T, "sd_targets", .14), (_S, "sd_snap_share", .04)],
        ("WR", "no2"):     [(_T, "sd_targets", .11), (_S, "sd_snap_share", .15)]}
REST = {("RB", "starter"): [(_C, "sd_carries", .26), (_T, "sd_targets", .33), (_S, "sd_snap_share", .32)],
        ("RB", "no2"):     [(_C, "sd_carries", .44), (_T, "sd_targets", .19), (_S, "sd_snap_share", .31)],
        ("TE", "starter"): [(_T, "sd_targets", .24), (_S, "sd_snap_share", .32)],
        ("TE", "no2"):     [(_T, "sd_targets", .30), (_S, "sd_snap_share", .25)],
        # Receivers have no heir: the next man by snaps is usually already on
        # the field every play, so his measured share is small and the third
        # receiver would out-inherit the second. The whole room is treated as
        # one committee instead, splitting next and rest together by targets.
        ("WR", "starter"): [(_T, "sd_targets", .72), (_S, "sd_snap_share", .76)],
        ("WR", "no2"):     [(_T, "sd_targets", .56), (_S, "sd_snap_share", .67)]}


# What each heir gained, as a share of the absent player's per-game usage,
# by his rank in the room on that stat (1 = busiest remaining, 3 = third or
# lower). dd/absence.py, 2019-2025, first missed games. The busiest receiver
# left gains almost nothing when a WR1 sits; the depth receivers take it.
RANK_RATES = {
    ("RB", "starter", "carries"): {1: .51, 2: .21, 3: .08},
    ("RB", "starter", "targets"): {1: .29, 2: .31, 3: .14},
    ("RB", "starter", "snaps"):   {1: .40, 2: .32, 3: .13},
    ("RB", "no2", "carries"):     {1: .26, 2: .15, 3: .08},
    ("RB", "no2", "targets"):     {1: .21, 2: .18, 3: .05},
    ("RB", "no2", "snaps"):       {1: .14, 2: .15, 3: .09},
    ("TE", "starter", "targets"): {1: .37, 2: .20, 3: .04},
    ("TE", "starter", "snaps"):   {1: .33, 2: .31, 3: .09},
    ("TE", "no2", "targets"):     {1: .32, 2: .11, 3: .05},
    ("TE", "no2", "snaps"):       {1: .15, 2: .17, 3: .16},
    ("WR", "starter", "targets"): {1: .10, 2: .20, 3: .19},
    ("WR", "starter", "snaps"):   {1: .04, 2: .19, 3: .23},
    ("WR", "no2", "targets"):     {1: .00, 2: .06, 3: .12},
    ("WR", "no2", "snaps"):       {1: .00, 2: .10, 3: .12},
}
RANKED_COLS = {
    "RB": [("b_carries", "sd_carries", "carries"), ("b_targets", "sd_targets", "targets"),
           ("b_snap_share", "sd_snap_share", "snaps")],
    "TE": [("b_targets", "sd_targets", "targets"), ("b_snap_share", "sd_snap_share", "snaps")],
    "WR": [("b_targets", "sd_targets", "targets"), ("b_snap_share", "sd_snap_share", "snaps")],
}


# Backup quarterbacks. The QB model reads volume and context only, nothing on
# efficiency, so a backup priced on his games as a backup projects like one,
# and given a starter's workload he projects like a starter. Neither is right.
# He is priced on his own career starts (a start: 15+ attempts or 70%+ of the
# snaps), blended towards a typical fill-in's workload when he has few, and
# only part of that boost is applied: starts / (starts + QB_START_K). Tested
# on 143 spot starts 2021-2025: miss 6.17 -> 5.37 points a game, bias +3.75
# -> +0.79, and the same on either half of the games when fitted on the other.
QB_START_K = 6.0
QB_FILL_PRIOR = {"attempts": 29.9, "carries": 3.9, "snap_share": 0.89}
QB_HISTORY = CACHE / "qb_weekly.parquet"


def qb_history(refresh: bool = False) -> pd.DataFrame:
    """Every quarterback game since 2016, flagged when it was a start."""
    src = CACHE / "stats_player" / "stats_player_week_2026.parquet"
    stale = (not QB_HISTORY.exists() or refresh
             or (src.exists() and src.stat().st_mtime > QB_HISTORY.stat().st_mtime))
    if not stale:
        return pd.read_parquet(QB_HISTORY)
    w = _weekly(range(2016, 2027))
    q = w[w.position == "QB"].copy()
    q["start"] = (q.attempts >= 15) | (q.snap_share.fillna(0) >= 0.7)
    q.to_parquet(QB_HISTORY)
    return q


def career_starts(player_id: str, season: int, week: int) -> tuple[int, dict]:
    q = qb_history()
    s = q[(q.player_id == player_id) & q.start
          & ((q.season < season) | ((q.season == season) & (q.week < week)))]
    n = len(s)
    k = QB_START_K
    return n, {c: (s[c].sum() + k * v) / (n + k) for c, v in QB_FILL_PRIOR.items()}


# Weather, entered by hand per game in model/data/weather.csv (season, week,
# team, wind_mph, precip) until forecasts can be fetched. Betting lines
# already move with a bad forecast; these are what is left after them, in
# points, measured on 2020-2025 against the model's own out-of-sample
# projections. Strong wind is 15 mph sustained or more; rain or snow is
# precipitation expected during the game. Left out of every season in turn,
# the adjustment improved the bad-weather games in all six (miss 5.51 ->
# 5.34) and never changed direction. Light wind and cold did nothing
# measurable. Indoor games are never adjusted.
WEATHER_FILE = Path(__file__).resolve().parent.parent / "data" / "weather.csv"
WIND_15 = {"QB": -1.28, "WR": -0.58, "TE": -0.96, "RB": -0.39}
WET = {"QB": -0.86, "WR": -1.07, "TE": -0.71, "RB": -0.49}


def weather(season: int, week: int) -> pd.DataFrame:
    """This week's entries, one row per team (both teams in a game)."""
    if not WEATHER_FILE.exists():
        return pd.DataFrame(columns=["team", "wind_mph", "precip"])
    w = pd.read_csv(WEATHER_FILE)
    return w[(w.season == season) & (w.week == week)]


def apply_weather(te: pd.DataFrame, preds: pd.DataFrame, season: int, week: int,
                  position: str) -> pd.DataFrame:
    w = weather(season, week)
    if w.empty:
        return preds
    preds = preds.copy()
    adj = np.zeros(len(te)); desc = [""] * len(te)
    for _, r in w.iterrows():
        hit = (te.team == r.team).to_numpy()
        windy = pd.notna(r.wind_mph) and float(r.wind_mph) >= 15
        wet = str(r.precip).strip().lower() in ("1", "true", "yes", "rain", "snow")
        a = (WIND_15[position] if windy else 0.0) + (WET[position] if wet else 0.0)
        if not a:
            continue
        kind = "snow" if "snow" in (str(r.precip) + " " + str(r.get("note", ""))).lower() else "rain"
        bits = ([f"{float(r.wind_mph):.0f} mph wind"] if windy else []) + ([kind] if wet else [])
        adj[hit] = a
        for i in np.flatnonzero(hit):
            desc[i] = " and ".join(bits)
    moved = adj != 0
    for c in ["proj", "cond_points"] + [c for c in preds.columns
                                        if c.startswith(("q", "cq")) and c[1:].lstrip("q").isdigit()]:
        if c in preds:
            preds.loc[moved, c] = (preds.loc[moved, c] + adj[moved]).clip(lower=0)
    te["weather_adj"] = adj
    te["weather_desc"] = desc
    return preds


SCALE = {"scale": {"carries", "targets", "snaps"}, "scale_carries": {"carries"},
         "scale_targets": {"targets"}, "scale_snaps": {"snaps"}}
USAGE_KINDS = [("carries", ["carries", "carry_share", "rz_carries", "gl_carries"]),
               ("targets", ["targets", "target_share", "rz_targets"]),
               ("snaps", ["snap_share"])]


def usage_kind(col: str) -> str | None:
    for kind, stems in USAGE_KINDS:
        if any(col.endswith(s) or f"_{s}" in col for s in stems):
            return kind
    return None


def bump_share(te: pd.DataFrame, hit, col: str, old: pd.Series) -> None:
    """Move a share by the volume an heir just gained, as a share of the team.

    This used to scale the share by how far the volume grew, which is right
    for a back already carrying the ball and absurd for one who was not:
    Patrick Ricard, a fullback at 0.4 carries a game, inherited about 3.7 from
    Cam Skattebo, his carry share went from 0.44 to 4.17, and the model read
    him as a workhorse at 13.4 points. Added volume over the team's projected
    plays, capped at the whole of it, cannot do that.
    """
    share, team = {"b_carries": ("b_carry_share", "proj_team_rush_att"),
                   "b_targets": ("b_target_share", "proj_team_pass_att")}.get(col, (None, None))
    if share is None or share not in te:
        return
    added = te.loc[hit, col] - old
    if team in te:
        per = te.loc[hit, team].replace(0, np.nan)
        te.loc[hit, share] = (te.loc[hit, share].fillna(0) + (added / per).fillna(0)).clip(0, 1)
    else:
        te.loc[hit, share] = te.loc[hit, share].clip(0, 1)


def role_overrides(te: pd.DataFrame, season: int, week: int,
                   position: str, sources: pd.DataFrame | None = None) -> pd.DataFrame:
    if not ROLE_FILE.exists():
        return te
    # The absent man is looked up here, not in te: te is the rankable pool, and
    # once the official report marks him out he is dropped from it, which used
    # to skip every entry pricing his teammates for his absence.
    src_pool = sources if sources is not None else te
    r = pd.read_csv(ROLE_FILE)
    r = r[(r.season == season) & (r.week == week)
          & (r.position.str.upper() == position.upper())]
    if r.empty:
        return te
    te = te.copy()
    for _, row in r.iterrows():
        hit = te.player_name == row.player
        if isinstance(row.get("team"), str) and row.team:
            hit &= te.team == row.team
        if not hit.any():
            print(f"  role.csv: {row.player} is not in the {position} rows")
            continue
        if row.basis == "last_season":
            for name, (_, prior, kind) in PAIRS.items():
                col = f"b_{name}"
                if kind == "role" and col in te and prior in te:
                    val = te.loc[hit, prior]
                    te.loc[hit & val.notna(), col] = val
        elif row.basis == "qb_starts":
            pid = te.loc[hit, "player_id"].iloc[0]
            n, v = career_starts(pid, season, week)
            te.loc[hit, "b_attempts"] = v["attempts"]
            te.loc[hit, "b_carries"] = v["carries"]
            te.loc[hit, "b_snap_share"] = v["snap_share"]
            te.loc[hit, "role_lambda"] = n / (n + QB_START_K)
            te.loc[hit, "role_starts"] = n
            te.loc[hit, "role_start_att"] = v["attempts"]
            te.loc[hit, "role_start_car"] = v["carries"]
        elif row.basis == "ranked":
            # Each heir is priced on what a player in his spot in the room has
            # historically gained: the busiest one left, the second, the rest.
            # Ranked per stat on this season's usage among everyone listed
            # for the same absent player.
            src = src_pool[src_pool.player_name == row.from_player]
            if isinstance(row.get("team"), str) and row.team:
                src = src[src.team == row.team]
            if src.empty:
                print(f"  role.csv: {row.from_player} is not in the {position} rows")
                continue
            s = src.iloc[0]
            role = row.get("absent_role") if isinstance(row.get("absent_role"), str) else "starter"
            wt = float(row.weight) if pd.notna(row.get("weight")) else 1.0
            prev_wt = te.loc[hit, "role_weight"] if "role_weight" in te else pd.Series(float("nan"), index=te.index[hit])
            te.loc[hit, "role_weight"] = [wt if pd.isna(x) else max(x, wt) for x in prev_wt]
            prev_role = te.loc[hit, "role_absent"] if "role_absent" in te else pd.Series(None, index=te.index[hit])
            te.loc[hit, "role_absent"] = ["starter" if "starter" in (str(x), role) else role for x in prev_role]
            same = (r.basis == "ranked") & (r.from_player == row.from_player)
            if isinstance(row.get("team"), str) and row.team:
                same &= r.team == row.team
            peers = r[same].player.unique()
            mates = (te[te.player_name.isin(peers)].drop_duplicates("player_name")
                     .set_index("player_name"))
            for col, sd, stat in RANKED_COLS.get(position.upper(), []):
                rk = int(mates[sd].fillna(0).rank(ascending=False, method="first").get(row.player, 3))
                rate = RANK_RATES.get((position.upper(), role, stat), {}).get(min(rk, 3), 0.0)
                old = te.loc[hit, col].fillna(0)
                te.loc[hit, col] = old + wt * rate * (s[sd] if pd.notna(s[sd]) else 0)
                bump_share(te, hit, col, old)
            te.loc[hit, "b_snap_share"] = te.loc[hit, "b_snap_share"].clip(upper=1.0)
        elif row.basis in SCALE:
            # A hand-set cut to a player's own usage: a starter eased back in
            # on a limited workload, or the backs who lose touches to him.
            # weight is the share kept. "scale" cuts all of it; the others cut
            # one kind. Only the blended b_ columns the model reads are cut, so
            # the season-to-date figures a note quotes stay what he did.
            wt = float(row.weight) if pd.notna(row.get("weight")) else 1.0
            for c in te.columns:
                if c.startswith("b_") and usage_kind(c) in SCALE[row.basis]:
                    te.loc[hit, c] = te.loc[hit, c] * wt
            # A cut does not change why he is priced the way he is, so any
            # basis set by an earlier row (an heir's) stays for the note.
            print(f"  {position}: {row.player} keeps {wt:.0%} of his {row.basis} usage")
            continue
        elif row.basis in ("next", "rest"):
            # The measured structure: the next man below the absent one takes
            # one share, everyone else in the room splits another by how much
            # of each kind they were already getting. Rates depend on whether
            # the absent man was the starter or a backup, and the weight scales
            # the boost down when he has already missed games this season and
            # the heir's own numbers carry part of the change already.
            src = src_pool[src_pool.player_name == row.from_player]
            if src.empty:
                print(f"  role.csv: {row.from_player} is not in the {position} rows")
                continue
            s = src.iloc[0]
            role = row.get("absent_role") if isinstance(row.get("absent_role"), str) else "starter"
            rates = (NEXT if row.basis == "next" else REST).get((position.upper(), role), [])
            wt = float(row.weight) if pd.notna(row.get("weight")) else 1.0
            te.loc[hit, "role_weight"] = wt
            peers = r[(r.basis == "rest") & (r.from_player == row.from_player)].player
            mates = te[te.player_name.isin(peers)].set_index("player_name")
            for col, sd, share in rates:
                frac = 1.0
                if row.basis == "rest":
                    w = mates[sd].fillna(0)
                    frac = (w / w.sum()).get(row.player, 0) if w.sum() > 0 else 1 / max(len(w), 1)
                old = te.loc[hit, col].fillna(0)
                te.loc[hit, col] = old + wt * share * frac * (s[sd] if pd.notna(s[sd]) else 0)
                bump_share(te, hit, col, old)
            te.loc[hit, "b_snap_share"] = te.loc[hit, "b_snap_share"].clip(upper=1.0)
        elif row.basis == "inherit_split":
            # A committee: the starter's work goes to the whole room, each stat
            # split by how much of it each heir was already getting.
            src = src_pool[src_pool.player_name == row.from_player]
            heirs = r[(r.basis == "inherit_split") & (r.from_player == row.from_player)].player
            mates = te[te.player_name.isin(heirs)]
            if src.empty or mates.empty:
                print(f"  role.csv: cannot split {row.from_player}'s work")
                continue
            s = src.iloc[0]
            for col, sd, share in SPLIT.get(position.upper(), []):
                w = mates.set_index("player_name")[sd].fillna(0)
                frac = (w / w.sum()).get(row.player, 0) if w.sum() > 0 else 1 / len(w)
                old = te.loc[hit, col].fillna(0)
                te.loc[hit, col] = old + share * frac * (s[sd] if pd.notna(s[sd]) else 0)
                bump_share(te, hit, col, old)
            te.loc[hit, "b_snap_share"] = te.loc[hit, "b_snap_share"].clip(upper=1.0)
        elif row.basis == "inherit":
            src = src_pool[src_pool.player_name == row.from_player]
            if src.empty:
                print(f"  role.csv: {row.from_player} is not in the {position} rows")
                continue
            s = src.iloc[0]
            for col, sd, share in INHERIT.get(position.upper(), []):
                old = te.loc[hit, col].fillna(0)
                te.loc[hit, col] = old + share * (s[sd] if pd.notna(s[sd]) else 0)
                bump_share(te, hit, col, old)
            te.loc[hit, "b_snap_share"] = te.loc[hit, "b_snap_share"].clip(upper=1.0)
        if pd.notna(row.depth_rank):
            te.loc[hit, "depth_rank"] = float(row.depth_rank)
        # Carried to the published lists so the note can say why he is priced
        # the way he is, instead of "his teammate's work is not priced in".
        te.loc[hit, "role_basis"] = row.basis
        src_name = row.get("from_player") if isinstance(row.get("from_player"), str) else None
        if src_name:
            # A man inheriting from two absent teammates names both of them.
            if "role_from" not in te:
                te["role_from"] = ""
            prev = te.loc[hit, "role_from"].astype(object)
            te.loc[hit, "role_from"] = [src_name if not isinstance(x, str) or x in ("", "nan", "None")
                                        else (x if src_name in x.split(" and ") else f"{x} and {src_name}")
                                        for x in prev]
        else:
            te.loc[hit, "role_from"] = None
        print(f"  {position}: pricing {row.player} on {row.basis}"
              + (f", depth {int(row.depth_rank)}" if pd.notna(row.depth_rank) else ""))
    return te


# Each team's pass catchers' target shares, added up, and each player's part
# of that total. Every player's share is his own recent average, taken over
# games with different teammates around him, so a team's shares can add to
# far more or less than the 100% a real game splits (Philadelphia, week 12:
# 119%, with DeVonta Smith's 12-of-21 return game on top of Lemon and Cooper's
# numbers from the games he missed). Backtested 2022-2025 as model inputs,
# counting a player only if he played his team's previous game and is not
# out (in training and test alike): whole-list Spearman +0.0009 (better in
# 133 position-weeks, worse in 83), average miss 2.695 -> 2.687, startable
# pairwise +0.0006 (not significant), and the over-projection of teams over
# 120% cut from -0.56 to -0.36.
# Training counts the players who played that week; the live board counts
# the players who played their team's last game or are marked back, and
# have not been ruled out.
TEAM_TOTAL_POS = ("RB", "WR", "TE")
TEAM_TOTAL_FEATS = ["team_tgt_total", "tgt_share_of_total"]


def ppg_table(seasons=range(FIRST_IN_SEASON, 2027)) -> pd.DataFrame:
    """PPR points a game played, recent games counting more, after each game.

    One source for training and the live board alike: the weekly stats file,
    regular season, a game being a week with a stats line. The panel writes a
    zero for a rostered man's missed week and the live rows have no row at all,
    so computing it from either would have meant two different numbers.
    """
    from . import ingest
    out = []
    for s in seasons:
        try:
            st = pd.read_parquet(ingest.fetch("stats_player", s))
        except Exception:
            continue
        st = st[st.season_type.eq("REG")][["player_id", "week", "fantasy_points_ppr"]]
        out.append(st.assign(season=s))
    t = pd.concat(out).dropna(subset=["fantasy_points_ppr"])
    t = t.sort_values(["player_id", "season", "week"])
    t[PPG] = t.groupby(["player_id", "season"], sort=False).fantasy_points_ppr.transform(
        lambda x: x.ewm(halflife=PPG_HALFLIFE).mean())
    return t[["player_id", "season", "week", PPG]]


def add_ppg(d: pd.DataFrame, table: pd.DataFrame | None = None) -> pd.DataFrame:
    """Attach PPG as it stood before each row's week (strictly earlier games)."""
    table = ppg_table() if table is None else table
    d = d.drop(columns=[PPG], errors="ignore")
    left = d.reset_index().rename(columns={"index": "_i"})
    left["week"] = left.week.astype(int)
    right = table.assign(week=table.week.astype(int))
    m = pd.merge_asof(left.sort_values("week"), right.sort_values("week"),
                      on="week", by=["player_id", "season"], allow_exact_matches=False,
                      direction="backward")
    d[PPG] = m.set_index("_i")[PPG].reindex(d.index).to_numpy() if "_i" in m else np.nan
    return d


def add_team_target_total(d: pd.DataFrame, playing: pd.Series) -> pd.DataFrame:
    d = d.copy()
    live = playing & d.position.isin(TEAM_TOTAL_POS) & d.b_target_share.notna()
    tot = d[live].groupby(["season", "week", "team"]).b_target_share.transform("sum")
    d["team_tgt_total"] = np.nan
    d.loc[live, "team_tgt_total"] = tot
    d["tgt_share_of_total"] = d.b_target_share / d.team_tgt_total
    return d


def predict_week(season: int, week: int, panel: pd.DataFrame | None = None,
                 train_seasons=None) -> dict:
    """Wilson's board for one in-season week, one list per position and format."""
    from .config import LIST_DEPTH, LISTS, POSITIONS
    from .features import rankable
    from .model import PositionModel, rank_frame
    if panel is None:
        panel = training_panel()
    panel = usable(panel) if train_seasons is None \
        else panel[panel.season.isin(list(train_seasons))]
    rows = target_rows(season, week)
    # Training: the team total over the pass catchers who played in their
    # team's previous game and were not out - what a game day can know. The
    # first version counted the players who played that same week, which the
    # model read as a tell (a blank total meant he did not play) and which
    # made the gain look five times its real size.
    keys = ["season", "week", "player_id"]
    wk_all = build()[keys + ["team", "snap_share"]].drop_duplicates(keys)
    weeks = wk_all.groupby(["season", "team"]).week.apply(lambda x: sorted(set(x))).to_dict()
    prev = {(s, t, w): ws[i - 1] for (s, t), ws in weeks.items() for i, w in enumerate(ws) if i}
    on_field = set(map(tuple, wk_all[wk_all.snap_share.fillna(0) > 0][keys].to_numpy()))
    panel_b = blend(panel, K_ROLE_POS, K_EFF)
    ppg = ppg_table()
    panel_b = add_ppg(panel_b, ppg)
    was_on = np.array([(s, prev.get((s, t, w)), pid) in on_field
                       for s, t, w, pid in zip(panel_b.season, panel_b.team, panel_b.week, panel_b.player_id)])
    panel_b = add_team_target_total(panel_b, pd.Series(was_on, index=panel_b.index) & panel_b.is_out.fillna(0).eq(0))
    # This week: every position's rows after the role overrides (an heir's
    # boost or a hand cut moves his share), then the team total over the pass
    # catchers not ruled out, here or on Sleeper.
    # "Playing" this week is what a game day can know: he played in his
    # team's last game, or he is marked back by hand (returning.csv, or an
    # ease-in row), and nobody has ruled him out. Everyone not ruled out put
    # the live totals at 123% on average against training's 100%, because it
    # counted depth players with old shares who do not get on the field.
    from .heirs import bare, ruled_out
    gone = ruled_out(season, week)
    gone = set(zip(gone.key, gone.team))
    wk = build()
    wk = wk[(wk.season == season) & (wk.week < week)]
    last = wk.groupby("team").week.max()
    recent = set(wk[wk.week.eq(wk.team.map(last)) & wk.snap_share.fillna(0).gt(0)].player_id)
    back = set().union(*[set(returning(season, week, p)) for p in TEAM_TOTAL_POS])
    if ROLE_FILE.exists():
        hand = pd.read_csv(ROLE_FILE)
        back |= set(hand[(hand.season == season) & (hand.week == week)
                         & hand.basis.astype(str).str.startswith("scale")].player)
    rows = add_ppg(rows, ppg)
    tes, raws = {}, {}
    for pos in POSITIONS:
        raw = blend(rankable(rows, pos), K_ROLE_POS, K_EFF)
        everyone = blend(rankable(rows.assign(is_out=0), pos), K_ROLE_POS, K_EFF)
        raws[pos] = raw
        tes[pos] = role_overrides(raw, season, week, pos, sources=everyone)
    allte = pd.concat([tes[p].assign(_pos=p) for p in TEAM_TOTAL_POS if p in tes])
    playing = pd.Series([(bare(n), t) not in gone and (pid in recent or n in back)
                         for n, t, pid in zip(allte.player_name, allte.team, allte.player_id)], index=allte.index)
    allte = add_team_target_total(allte, playing)
    for p in TEAM_TOTAL_POS:
        if p in tes:
            part = allte[allte._pos == p]
            tes[p] = tes[p].assign(team_tgt_total=part.team_tgt_total.to_numpy(),
                                   tgt_share_of_total=part.tgt_share_of_total.to_numpy())
            raws[p] = raws[p].assign(team_tgt_total=tes[p].team_tgt_total,
                                     tgt_share_of_total=tes[p].tgt_share_of_total)
    out = {}
    for pos in POSITIONS:
        feats = features_final(pos) + (TEAM_TOTAL_FEATS if pos in TEAM_TOTAL_POS else []) \
            + ([PPG] if pos in PPG_POS else [])
        tr_all = rankable(panel_b, pos)
        raw = raws[pos]
        te = tes[pos]
        for scoring in LISTS[pos]:
            col = f"actual_{scoring}"
            tr = tr_all[tr_all[col].notna()].copy()
            m = PositionModel(pos, scoring, features=feats)
            m.fit(tr)
            preds = m.predict(te)
            if "role_lambda" in te and te.role_lambda.notna().any():
                # Only part of a backup quarterback's career-start boost.
                lam = te.role_lambda.to_numpy()
                hit = ~np.isnan(lam)
                base = m.predict(raw.loc[te.index])
                num = [c for c in preds.columns if pd.api.types.is_numeric_dtype(preds[c])]
                preds = preds.copy()
                for c in num:
                    preds.loc[hit, c] = (base.loc[hit, c].to_numpy()
                                         + lam[hit] * (preds.loc[hit, c].to_numpy() - base.loc[hit, c].to_numpy()))
            preds = apply_weather(te, preds, season, week, pos)
            back = returning(season, week, pos)
            if "role_basis" in te:
                # A backup handed the job is playing: that is the premise of
                # pricing him on his career starts. Without this the hurdle
                # read his empty season as a scratch and Tanner McKee, starting
                # for an injured Jalen Hurts, projected at zero.
                back = set(back) | set(te.player_name[te.role_basis.eq("qb_starts")])
            if ASSUME_QUESTIONABLE_PLAY:
                back = set(back) | questionable(te)
            if back:
                hit = te.player_name.isin(back).to_numpy()
                if hit.any():
                    preds = preds.copy()
                    preds.loc[hit, "p_play"] = 1.0
                    preds.loc[hit, "proj"] = preds.loc[hit, "cond_points"]
                    for q in range(10, 100, 10):
                        preds.loc[hit, f"q{q}"] = preds.loc[hit, f"cq{q}"]
                    print(f"  {pos} {scoring}: assuming "
                          + ", ".join(te.player_name[hit]) + " plays")
            if "role_basis" in te:
                # A backup quarterback is assumed to take no snaps (heirs.py).
                bk = te.role_basis.eq("backup").to_numpy()
                if bk.any():
                    preds = preds.copy()
                    preds.loc[bk, "p_play"] = 0.0
                    for c in ["proj"] + [f"q{q}" for q in range(10, 100, 10)]:
                        if c in preds:
                            preds.loc[bk, c] = 0.0
            ranked = rank_frame(te, preds, LIST_DEPTH[pos] * 3)
            ranked["learner"] = m.chosen_
            out[(pos, scoring)] = ranked
    return out
