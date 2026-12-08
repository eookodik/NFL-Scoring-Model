import argparse
from pathlib import Path
import pandas as pd

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--season',type=int,required=True)
    a=p.parse_args()
    out=Path('data/raw'); out.mkdir(parents=True,exist_ok=True)
    base='https://github.com/nflverse/nflverse-data/releases/download'
    schedule=pd.read_csv(base+'/schedules/games.csv',low_memory=False)
    schedule=schedule.loc[schedule.season.eq(a.season)].copy()
    if schedule.empty: raise ValueError('No schedule rows for season')
    schedule.to_csv(out/f'schedule_{a.season}.csv',index=False)
    pbp=pd.read_parquet(base+f'/pbp/play_by_play_{a.season}.parquet')
    if pbp.empty: raise ValueError('Empty play-by-play dataset')
    pbp.to_parquet(out/f'pbp_{a.season}.parquet',index=False)
    print(f'Schedule rows: {len(schedule)}; play rows: {len(pbp)}')
if __name__=='__main__': main()
