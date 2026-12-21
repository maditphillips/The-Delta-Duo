"""Step 21: does adding the 2026 games change the Ravens result? Smaller model that can include 2026.

Usage: python3 model_2026check.py DATA_DIR  (pbp_slim.parquet, pbp_deep.parquet, games.csv, team_games.csv)
       ->  writes model_2026check.csv
2026 has no coverage/pressure tracking data yet, so this model keeps only variables available for every season:
pregame spread, size of lead, home, 1st-half defensive EPA (season), pass rate over expected when leading (season),
first season of a new head coach. Fit on 2020-2025 and on 2020-2026, each with a Ravens indicator.
Sample: games where the team led by 1-16 entering the 4th quarter / at halftime. Logistic regression, errors clustered by team.
"""
import sys, os
import numpy as np
import pandas as pd
import statsmodels.formula.api as smf

d = sys.argv[1]
out = os.path.dirname(os.path.abspath(__file__))
q = pd.read_parquet(f'{d}/pbp_deep.parquet', columns=['season', 'qtr', 'play_type', 'qb_kneel', 'qb_spike', 'defteam', 'posteam',
                                                      'epa', 'score_differential', 'pass_oe'])
q = q[(q.qtr <= 4) & q.play_type.isin(['pass', 'run']) & (q.qb_kneel == 0) & (q.qb_spike == 0)]
d1h = q[q.qtr <= 2].groupby(['season', 'defteam']).epa.mean().rename('def_epa_1h').reset_index().rename(columns={'defteam': 'team'})
proe = q[(q.qtr >= 3) & q.score_differential.between(1, 16)].groupby(['season', 'posteam']).pass_oe.mean().rename('proe').reset_index().rename(columns={'posteam': 'team'})
p = pd.read_parquet(f'{d}/pbp_slim.parquet', columns=['game_id', 'season', 'qtr', 'home_team', 'away_team', 'home_coach', 'away_coach',
                                                       'total_home_score', 'total_away_score'])
hc = pd.concat([p[['season', 'home_team', 'home_coach']].set_axis(['season', 'team', 'coach'], axis=1),
                p[['season', 'away_team', 'away_coach']].set_axis(['season', 'team', 'coach'], axis=1)])
hc = hc[hc.season >= 2015].groupby(['team', 'season']).coach.agg(lambda c: c.mode()[0]).reset_index().sort_values(['team', 'season'])
hc['new_hc'] = (hc.coach != hc.groupby('team').coach.shift()).astype(int)
p = p[p.season.between(2020, 2026)]
m2 = p[p.qtr <= 2].groupby('game_id')[['total_home_score', 'total_away_score']].max()
m3 = p[p.qtr <= 3].groupby('game_id')[['total_home_score', 'total_away_score']].max()
gm = pd.DataFrame({'m2': m2.total_home_score - m2.total_away_score, 'm3': m3.total_home_score - m3.total_away_score}).reset_index()
t = pd.read_csv(f'{out}/team_games.csv')
t = t[t.season.between(2020, 2026)].merge(gm, on='game_id').merge(pd.read_csv(f'{d}/games.csv', usecols=['game_id', 'spread_line']), on='game_id', how='left')
t['home'] = (t.game_id.str.split('_').str[-1] == t.team).astype(int)
s = np.where(t.home == 1, 1, -1)
t['exp_margin'] = s * t.spread_line; t['lead_half'] = s * t.m2; t['lead_q4'] = s * t.m3
t['lost'] = (t.pf < t.pa).astype(int); t['ravens'] = (t.team == 'BAL').astype(int)
t = t.merge(d1h, on=['season', 'team'], how='left').merge(proe, on=['season', 'team'], how='left').merge(hc[['team', 'season', 'new_hc']], on=['team', 'season'], how='left')
for c in ('def_epa_1h', 'proe'):
    t[c] = (t[c] - t[c].mean()) / t[c].std()
rows = []
for lead, lab in (('lead_q4', 'Led by 1-16 entering the 4th'), ('lead_half', 'Led by 1-16 at halftime')):
    for yrs in ((2020, 2025), (2020, 2026)):
        x = t[t[lead].between(1, 16) & t.season.between(*yrs)].dropna(subset=['exp_margin', 'def_epa_1h', 'proe', 'new_hc']).reset_index(drop=True)
        m = smf.logit(f'lost ~ exp_margin + {lead} + home + def_epa_1h + proe + new_hc + ravens', data=x).fit(
            disp=0, cov_type='cluster', cov_kwds={'groups': x.team.astype('category').cat.codes.values})
        ci = m.conf_int().loc['ravens']
        b = x[x.team == 'BAL']
        rows.append({'sample': lab, 'seasons': f'{yrs[0]}-{yrs[1]}', 'games': len(x), 'ravens_games': len(b),
                     'ravens_lost': int(b.lost.sum()), 'ravens_odds_ratio': np.exp(m.params['ravens']),
                     'ci_low': np.exp(ci[0]), 'ci_high': np.exp(ci[1]), 'p_value': m.pvalues['ravens']})
r = pd.DataFrame(rows)
r.round(3).to_csv(f'{out}/model_2026check.csv', index=False)
print(r.round(3).to_string(index=False))
