"""Pregame game-script risk, paired residual simulation and walk-forward test."""
import argparse
from pathlib import Path
import numpy as np
import pandas as pd
from sklearn.linear_model import Ridge
from sklearn.preprocessing import StandardScaler
from sklearn.pipeline import make_pipeline
from advanced import grade

def state_table(p):
    required={'game_id','play_id','posteam','defteam','qtr','score_differential','play_type','game_seconds_remaining','drive','epa'}
    if required-set(p.columns): raise ValueError(f'Missing state columns: {required-set(p.columns)}')
    p=p.sort_values(['game_id','play_id']).copy()
    p['seconds']=p.groupby('game_id').game_seconds_remaining.diff().mul(-1)
    p['seconds']=p.seconds.where(p.drive.eq(p.groupby('game_id').drive.shift()) & p.seconds.between(1,60))
    p=p[p.play_type.isin(['pass','run']) & p.qtr.isin([3,4]) & p.posteam.notna() & p.defteam.notna() & p.score_differential.notna()].copy()
    p['state']=np.select([p.score_differential.ge(14),p.score_differential.le(-14)],['ahead14','behind14'],default='within14')
    p['run']=p.play_type.eq('run').astype(float)
    p['success']=p.epa.gt(0).astype(float).where(p.epa.notna())
    return p.groupby(['game_id','posteam','defteam','state']).agg(plays=('play_id','size'),drives=('drive','nunique'),epa=('epa','mean'),success=('success','mean'),run_rate=('run','mean'),seconds=('seconds','mean')).reset_index()

def state_features(h,team,opp,state):
    # Shrink sparse team/state samples toward the same-state league mean.
    out=[]
    for col,prior in [('epa',.0),('success',.45),('run_rate',.45),('seconds',28)]:
        league=h[h.state.eq(state)]
        def avg(d):
            d=d[d[col].notna()]
            return (d[col]*d.plays).sum()/d.plays.sum() if len(d) and d.plays.sum()>0 else prior
        mu=avg(league)
        for mask in [league.posteam.eq(team),league.defteam.eq(opp)]:
            d=league[mask & league[col].notna()]; n=d.plays.sum()
            out.append(((d[col]*d.plays).sum()+100*mu)/(n+100))
    return out

def main():
    p=argparse.ArgumentParser();p.add_argument('--season',type=int,required=True);p.add_argument('--cutoff',type=int,required=True);a=p.parse_args()
    out=Path('reports/generated')
    d=pd.read_csv(out/'advanced_predictions.csv')
    # Prespecified simple scoring baseline; no selection from the current test week.
    d=d[d.version.eq('V1_score')].copy().sort_values(['week','game_id'])
    g=pd.read_csv(f'data/raw/schedule_{a.season}.csv')
    g=g[g.game_type.eq('REG')].copy()
    raw=pd.read_parquet(f'data/raw/pbp_{a.season}.parquet')
    past=g[g.week.le(a.cutoff)&g.home_score.notna()&g.away_score.notna()]
    st=state_table(raw[raw.game_id.isin(past.game_id)]).merge(past[['game_id','week']],on='game_id')
    st.to_csv(out/'game_script_team_states.csv',index=False)
    finals=past[['game_id','away_score','home_score']]
    d=d.merge(finals,on='game_id',how='left')
    training=[]; results=[]
    for week, slate in d.groupby('week'):
        h=st[st.week.lt(week)]
        prior=d[d.week.lt(week)&d.away_score.notna()&d.home_score.notna()]
        pending=[]
        # Paired errors retain observed team-score correlation.
        ea=(prior.away_score-prior.away_projection).to_numpy()
        eh=(prior.home_score-prior.home_projection).to_numpy()
        for q in slate.itertuples():
            gap=abs(q.home_projection-q.away_projection)
            fav_home=q.home_projection>=q.away_projection
            fav, dog=(q.home_team,q.away_team) if fav_home else (q.away_team,q.home_team)
            x=[gap,q.projection]+state_features(h,fav,dog,'ahead14')+state_features(h,dog,fav,'behind14')
            risk=np.nan; over=np.nan; adj_a=q.away_projection; adj_h=q.home_projection
            if len(prior)>=30:
                # Approximate final margin distribution, not halftime margin or live odds.
                sa=np.maximum(0,q.away_projection+ea); sh=np.maximum(0,q.home_projection+eh)
                risk=float(np.mean(np.abs(sh-sa)>=14))
                if pd.notna(q.target): over=float(np.mean(sa+sh>q.target))
            if len(training)>=50:
                xx=np.array([t[0] for t in training]); yy=np.array([t[1] for t in training])
                m=make_pipeline(StandardScaler(),Ridge(alpha=100))
                m.fit(xx,yy)
                cf,cd=m.predict([x])[0]
                # Corrections learned from prior out-of-sample baseline errors only.
                adj_a=max(0,q.away_projection+(cd if fav_home else cf))
                adj_h=max(0,q.home_projection+(cf if fav_home else cd))
            actual=q.actual_total
            if pd.notna(q.away_score) and pd.notna(q.home_score):
                er_a=q.away_score-q.away_projection; er_h=q.home_score-q.home_projection
                pending.append((x,[er_h,er_a] if fav_home else [er_a,er_h]))
            base=dict(game_id=q.game_id,week=week,away_team=q.away_team,home_team=q.home_team,baseline_total=q.projection,baseline_gap=gap,blowout14_frequency=risk,baseline_over_frequency=over,consensus_total=q.consensus_total,target=q.target,actual_total=actual,actual_margin=abs(q.home_score-q.away_score) if pd.notna(q.home_score) else np.nan,correction_fitted=len(training)>=50)
            for version,aa,hh in [('V1_comparable',q.away_projection,q.home_projection),('V6_game_script',adj_a,adj_h)]:
                total=aa+hh
                freq=float(np.mean(np.maximum(0,aa+ea)+np.maximum(0,hh+eh)>q.target)) if len(prior)>=30 and pd.notna(q.target) else np.nan
                results.append(dict(**base,version=version,away_projection=aa,home_projection=hh,projection=total,over_frequency=freq,risk_flag='HIGH' if pd.notna(risk) and risk>=.5 else ('ELEVATED' if pd.notna(risk) and risk>=.35 else ('LOW' if pd.notna(risk) else 'INSUFFICIENT'))))
        training.extend(pending)
    df=pd.DataFrame(results)
    df.to_csv(out/'game_script_predictions.csv',index=False)
    tested=df[df.correction_fitted & df.actual_total.notna()]
    if len(tested):
        m=pd.DataFrame([dict(version=k,**grade(v)) for k,v in tested.groupby('version')]);m.to_csv(out/'game_script_comparison.csv',index=False);print(m.to_string(index=False))
        q=tested[tested.version.eq('V6_game_script')].copy()
        bands=[]
        for flag,v in q.groupby('risk_flag'):
            sel=v[v.projection.gt(v.consensus_total)&v.target.notna()]
            bands.append(dict(risk_flag=flag,n=len(v),actual_blowouts=int(v.actual_margin.ge(14).sum()),selected=len(sel),wins=int(sel.actual_total.gt(sel.target).sum()),losses=int(sel.actual_total.lt(sel.target).sum()),pushes=int(sel.actual_total.eq(sel.target).sum())))
        pd.DataFrame(bands).to_csv(out/'game_script_risk_bands.csv',index=False)
        print(pd.DataFrame(bands).to_string(index=False))
    print('State rows:',len(st),'Comparable fitted games:',len(tested)//2)
if __name__=='__main__':main()
