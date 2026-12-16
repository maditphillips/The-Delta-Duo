"""Step 20: do the Ravens blitz more than other teams in the 4th quarter?

Usage: python3 blitz_q4.py DATA_DIR  (pbp_deep.parquet)  ->  writes blitz_q4.csv
Opponent dropbacks. Three ways to measure "blitz":
  5+ rushers     - nflverse participation (NFL Next Gen Stats), 2020-2025
  FTN blitz      - FTN charting: any player beyond the usual rushers sent (n_blitzers > 0), 2022-2026
  Cover 0        - all-out man coverage, almost always paired with a blitz (participation), 2020-2025
Splits: all 4th quarters, and 4th quarter while leading by 1-16; plus 1st half for comparison. Rank 1 = most of 32.
"""
import sys, os
import numpy as np
import pandas as pd

d = sys.argv[1]
out = os.path.dirname(os.path.abspath(__file__))
q = pd.read_parquet(f'{d}/pbp_deep.parquet')
q = q[(q.qtr <= 4) & (q.qb_dropback == 1) & (q.qb_kneel == 0) & (q.qb_spike == 0)].copy()
q['rush5'] = (q.number_of_pass_rushers >= 5).where(q.number_of_pass_rushers.notna()).astype(float)
q['ftn_blitz'] = (q.n_blitzers > 0).where(q.n_blitzers.notna()).astype(float)
q['cover0'] = (q.defense_coverage_type == 'COVER_0').where(q.defense_coverage_type.notna()).astype(float)
q['lead'] = -q.score_differential
splits = {'1st half (all)': q.qtr <= 2, '4th quarter (all)': q.qtr == 4, '4th quarter, leading 1-16': (q.qtr == 4) & q.lead.between(1, 16)}
rows = []
for name, m in splits.items():
    x = q[m]
    for v, label in (('rush5', '5+ rushers (2020-25)'), ('ftn_blitz', 'FTN blitz (2022-26)'), ('cover0', 'Cover 0 (2020-25)')):
        t = x.groupby('defteam')[v].mean().dropna()
        n = x[x.defteam == 'BAL'][v].notna().sum()
        rows.append({'split': name, 'measure': label, 'BAL': t['BAL'], 'NFL_avg_other_teams': t.drop('BAL').mean(),
                     'BAL_rank_of_32': int(t.rank(ascending=False, method='min')['BAL']), 'BAL_dropbacks': n})
r = pd.DataFrame(rows)
r.round(3).to_csv(f'{out}/blitz_q4.csv', index=False)
pd.set_option('display.width', 200)
print(r.round(3).to_string(index=False))
# By season, 4th quarter all, 5+ rushers and FTN blitz
x = q[q.qtr == 4]
for v in ('rush5', 'ftn_blitz'):
    t = x.groupby(['season', 'defteam'])[v].mean().unstack()
    print(v, pd.DataFrame({'BAL': t['BAL'], 'NFL': t.drop(columns='BAL').mean(axis=1),
                           'rank': t.rank(axis=1, ascending=False, method='min')['BAL']}).dropna().round(3).to_string())
