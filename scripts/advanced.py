"""Week-frozen, walk-forward comparisons; no same-week outcomes in features."""
import argparse
from pathlib import Path
import numpy as np
import pandas as pd
from sklearn.impute import SimpleImputer
from sklearn.preprocessing import StandardScaler
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from backtest import features

GROUPS=[
 ['epa','success','pass_epa','rush_epa'],
 ['expl_pass','expl_rush'],
 ['rz_td','drives','drive_td','plays','turnovers','pace','field_position']
]

def aggregate(p):
    required=['game_id','posteam','defteam','play_type','epa','yards_gained','yardline_100','touchdown','drive','interception','fumble_lost','game_seconds_remaining']
    missing=set(required)-set(p.columns)
    if missing: raise ValueError(f'Missing PBP columns: {missing}')
    p=p[p.posteam.notna()&p.defteam.notna()].copy()
    p=p.sort_values(['game_id','play_id'])
    p['elapsed']=p.groupby('game_id').game_seconds_remaining.diff().mul(-1)
    p['same_drive']=p.drive.eq(p.groupby('game_id').drive.shift())
    p['pace_play']=p.elapsed.where(p.same_drive & p.elapsed.between(1,60))
    p=p[p.play_type.isin(['pass','run'])].copy()
    p['pass_epa']=p.epa.where(p.play_type.eq('pass'))
    p['rush_epa']=p.epa.where(p.play_type.eq('run'))
    p['success']=p.epa.gt(0).astype(float).where(p.epa.notna())
    p['expl_pass']=p.yards_gained.ge(20).astype(float).where(p.play_type.eq('pass')&p.yards_gained.notna())
    p['expl_rush']=p.yards_gained.ge(10).astype(float).where(p.play_type.eq('run')&p.yards_gained.notna())
    p['turnovers']=p.interception.fillna(0)+p.fumble_lost.fillna(0)
    p['rz']=p.yardline_100.le(20)
    # Offensive TD only; defensive returns must not count.
    if 'td_team' in p: p['off_td']=p.touchdown.eq(1)&p.td_team.eq(p.posteam)
    else: p['off_td']=np.nan
    keys=['game_id','posteam','defteam']
    a=p.groupby(keys).agg(epa=('epa','mean'),yards_per_play=('yards_gained','mean'),success=('success','mean'),pass_epa=('pass_epa','mean'),rush_epa=('rush_epa','mean'),expl_pass=('expl_pass','mean'),expl_rush=('expl_rush','mean'),plays=('epa','size'),turnovers=('turnovers','sum'),pace=('pace_play','mean')).reset_index()
    d=p[p.drive.notna()].groupby(keys+['drive']).agg(rz=('rz','max'),td=('off_td','max'),field_position=('yardline_100','first')).reset_index()
    d['rz_td']=d.td.astype(float).where(d.rz)
    b=d.groupby(keys).agg(drives=('drive','size'),drive_td=('td','mean'),rz_td=('rz_td','mean'),field_position=('field_position','mean')).reset_index()
    return a.merge(b,on=keys,how='left')

def advanced(hist,team,opp,cols):
    out=[]
    for col in cols:
        for mask in [hist.posteam.eq(team),hist.defteam.eq(opp)]:
            vals=hist.loc[mask,col].dropna()
            out.extend([vals.mean(),vals.tail(3).mean()])
    return out

def matchup_features(hist, team, opp):
    # Two-way opponent adjustment with ridge-like shrinkage, fit only on earlier weeks.
    out=[]
    for col in ['epa','pass_epa','rush_epa','expl_pass','expl_rush','rz_td']:
        h=hist[['posteam','defteam',col]].dropna()
        if h.empty:
            out.extend([np.nan]*3); continue
        mu=h[col].mean()
        off={}; defense={}
        for _ in range(5):
            z=h[col]-mu-h.defteam.map(defense).fillna(0)
            off=(z.groupby(h.posteam).sum()/(h.groupby('posteam').size()+4)).to_dict()
            z=h[col]-mu-h.posteam.map(off).fillna(0)
            defense=(z.groupby(h.defteam).sum()/(h.groupby('defteam').size()+4)).to_dict()
        a=off.get(team,0); b=defense.get(opp,0)
        out.extend([a,b,mu+a+b])
    return out

def grade(df):
    s=df[df.actual_total.notna()].copy()
    e=s.projection-s.actual_total
    v=s[s.consensus_total.notna() & (s.projection>s.consensus_total)].copy()
    result={'games':len(s),'MAE':e.abs().mean(),'RMSE':np.sqrt((e**2).mean()),'bias':e.mean(),'market_sample':len(v)}
    for label,shift in [('original',0),('minus3',3)]:
        delta=v.actual_total-(v.consensus_total-shift)
        w=int((delta>0).sum());l=int((delta<0).sum());p=int((delta==0).sum())
        result.update({label+'_wins':w,label+'_losses':l,label+'_pushes':p,label+'_rate':w/(w+l) if w+l else np.nan})
    return result

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--season',type=int,required=True)
    parser.add_argument('--cutoff',type=int,default=12)
    a=parser.parse_args()
    g=pd.read_csv(f'data/raw/schedule_{a.season}.csv')
    g=g[g.game_type.eq('REG')].copy()
    g['kickoff']=pd.to_datetime(g.gameday+' '+g.gametime,errors='raise')
    g=g.sort_values('kickoff')
    done=g[g.week.le(a.cutoff)&g.home_score.notna()&g.away_score.notna()].copy()
    raw=pd.read_parquet(f'data/raw/pbp_{a.season}.parquet')
    raw=raw[raw.game_id.isin(done.game_id)]
    ag=aggregate(raw).merge(done[['game_id','week','kickoff']],on='game_id').sort_values('kickoff')
    versions={'V1_score':[],'V2_efficiency':GROUPS[0],'V3_explosives':GROUPS[0]+GROUPS[1],'V4_drives':sum(GROUPS,[]),'V5_opponent':GROUPS[0]+GROUPS[1]}
    rows=[]; training={k:[] for k in versions}; outcomes=[]; weeks=[]
    for week in sorted(g[g.week.le(a.cutoff+1)].week.unique()):
        hist=done[done.week.lt(week)]
        ph=ag[ag.week.lt(week)]
        pending={k:[] for k in versions}; yy=[]
        for q in g[g.week.eq(week)].itertuples():
            fs={}
            for k,cols in versions.items():
                fs[k]=[features(hist,t,o,h)+advanced(ph,t,o,cols)+(matchup_features(ph,t,o) if k=='V5_opponent' else []) for t,o,h in [(q.away_team,q.home_team,False),(q.home_team,q.away_team,True)]]
            if len(outcomes)>=60:
                projections=[]
                for k in versions:
                    m=make_pipeline(SimpleImputer(strategy='median',keep_empty_features=True),StandardScaler(),Ridge(alpha=20))
                    m.fit(training[k],outcomes)
                    away,home=np.maximum(0,m.predict(fs[k]))
                    projections.append((k,away,home))
                projections.append(('ensemble_equal',np.mean([x[1] for x in projections]),np.mean([x[2] for x in projections])))
                for k,away,home in projections:
                    market=getattr(q,'total_line',np.nan)
                    actual=q.home_score+q.away_score if week<=a.cutoff else np.nan
                    rows.append(dict(version=k,game_id=q.game_id,week=week,away_team=q.away_team,home_team=q.home_team,away_projection=away,home_projection=home,projection=away+home,consensus_total=market,target=market-3,actual_total=actual))
            if week<=a.cutoff and pd.notna(q.home_score) and pd.notna(q.away_score):
                for k in versions: pending[k].extend(fs[k])
                yy.extend([q.away_score,q.home_score])
        for k in versions: training[k].extend(pending[k])
        outcomes.extend(yy)
    d=pd.DataFrame(rows)
    if d.empty: raise ValueError('Insufficient training data')
    out=Path('reports/generated');out.mkdir(parents=True,exist_ok=True)
    d.to_csv(out/'advanced_predictions.csv',index=False)
    ag.to_csv(out/'team_game_features.csv',index=False)
    metrics=pd.DataFrame([dict(version=k,**grade(v)) for k,v in d.groupby('version')])
    metrics.to_csv(out/'model_comparison.csv',index=False)
    print(metrics.to_string(index=False))
    print('PBP games:',ag.game_id.nunique(),'team-game rows:',len(ag))
    # Future-week rows have no actual scores by construction.
    assert d.loc[d.week.gt(a.cutoff),'actual_total'].isna().all()
if __name__=='__main__': main()
