"""Step 0: build the combined data files every other script reads.

Usage: python3 build_data.py DATA_DIR
DATA_DIR must hold nflverse files: pbp_YYYY.parquet (1999-2026, from release 'pbp'), part/p_YYYY.parquet (2020-2025,
release 'pbp_participation'), ftn/f_YYYY.parquet (2022-2026, release 'ftn_charting').
Writes DATA_DIR/pbp_slim.parquet (1999-2026, selected columns) and DATA_DIR/pbp_deep.parquet (2020-2026 joined to
participation and FTN charting).
"""
import sys, glob
import pandas as pd

d = sys.argv[1]
SLIM = ('game_id season season_type week home_team away_team posteam defteam qtr game_half down ydstogo yardline_100 '
        'game_seconds_remaining half_seconds_remaining play_type pass rush qb_dropback qb_kneel qb_spike shotgun no_huddle sack '
        'interception fumble_lost penalty penalty_team penalty_yards epa success wp vegas_wp home_wp total_home_score '
        'total_away_score score_differential posteam_score defteam_score yards_gained air_yards pass_oe xpass drive fixed_drive '
        'fixed_drive_result drive_play_count drive_time_of_possession home_coach away_coach home_score away_score timeout '
        'timeout_team play_clock punt_attempt field_goal_attempt fourth_down_converted fourth_down_failed third_down_converted '
        'third_down_failed first_down touchdown passer_player_name posteam_timeouts_remaining desc').split()
DEEP = ('play_id game_id season season_type week posteam defteam qtr down ydstogo yardline_100 game_seconds_remaining play_type '
        'pass rush qb_dropback qb_kneel qb_spike qb_scramble sack interception fumble_lost epa success wp score_differential '
        'yards_gained air_yards yards_after_catch complete_pass incomplete_pass cpoe pass_length pass_location run_location '
        'run_gap shotgun no_huddle pass_oe xpass first_down receiver_player_name passer_player_name rusher_player_name penalty '
        'penalty_team penalty_type touchdown fixed_drive qb_hit').split()
pd.concat([pd.read_parquet(f'{d}/pbp_{y}.parquet', columns=SLIM) for y in range(1999, 2027)]).to_parquet(f'{d}/pbp_slim.parquet')
x = pd.concat([pd.read_parquet(f'{d}/pbp_{y}.parquet', columns=DEEP) for y in range(2020, 2027)])
pa = pd.concat([pd.read_parquet(f) for f in sorted(glob.glob(f'{d}/part/p_*.parquet'))])
pa = pa.rename(columns={'nflverse_game_id': 'game_id'}).drop(columns=['old_game_id', 'possession_team'])
ft = pd.concat([pd.read_parquet(f) for f in sorted(glob.glob(f'{d}/ftn/f_*.parquet'))])
ft = ft.rename(columns={'nflverse_game_id': 'game_id', 'nflverse_play_id': 'play_id'})
ft = ft.drop(columns=['ftn_game_id', 'ftn_play_id', 'season', 'week', 'date_pulled']).drop_duplicates(['game_id', 'play_id'])
x = x.merge(pa, on=['game_id', 'play_id'], how='left').merge(ft, on=['game_id', 'play_id'], how='left', suffixes=('', '_ftn'))
x.to_parquet(f'{d}/pbp_deep.parquet')
print('slim + deep written;', len(x), 'deep rows')
