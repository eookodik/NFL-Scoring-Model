import argparse
from pathlib import Path
import numpy as np
import pandas as pd
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

def features(hist, team, opponent, home):
    def scores(t):
        a=hist[hist.away_team.eq(t)][['kickoff','away_score','home_score']].rename(columns={'away_score':'pf','home_score':'pa'})
        b=hist[hist.home_team.eq(t)][['kickoff','home_score','away_score']].rename(columns={'home_score':'pf','away_score':'pa'})
        return pd.concat([a,b]).sort_values('kickoff')
    def avg(s,col,n=None):
        s=s.tail(n) if n else s
        return (s[col].sum()+3*22)/(len(s)+3)
    t,o=scores(team),scores(opponent)
    return [avg(t,'pf'),avg(o,'pa'),avg(t,'pf',3),avg(o,'pa',3),avg(t,'pf',5),avg(o,'pa',5),float(home)]

def main():
    p=argparse.ArgumentParser();p.add_argument('--season',type=int,required=True);p.add_argument('--cutoff',type=int,default=12)
    a=p.parse_args()
    g=pd.read_csv(f'data/raw/schedule_{a.season}.csv')
    g=g[g.game_type.eq('REG')].copy()
    g['kickoff']=pd.to_datetime(g.gameday+' '+g.gametime,errors='raise')
    g=g.sort_values('kickoff')
    done=g[g.week.le(a.cutoff)&g.home_score.notna()&g.away_score.notna()].copy()
    rows=[]; X=[]; y=[]; ts=[]
    for q in g[g.week.le(a.cutoff+1)].itertuples():
        hist=done[done.kickoff.lt(q.kickoff)]
        feats=[features(hist,q.away_team,q.home_team,False),features(hist,q.home_team,q.away_team,True)]
        prior=np.array([t<q.kickoff for t in ts],dtype=bool)
        if prior.sum()>=60:
            model=make_pipeline(StandardScaler(),Ridge(alpha=10))
            model.fit(np.asarray(X)[prior],np.asarray(y)[prior])
            away,home=np.maximum(0,model.predict(feats))
            market=getattr(q,'total_line',np.nan)
            actual=q.home_score+q.away_score if q.week<=a.cutoff else np.nan
            rows.append(dict(game_id=q.game_id,week=q.week,kickoff=q.kickoff,away_team=q.away_team,home_team=q.home_team,away_projection=away,home_projection=home,projection=away+home,consensus_total=market,target=market-3,actual_total=actual))
        if q.week<=a.cutoff and pd.notna(q.home_score) and pd.notna(q.away_score):
            X.extend(feats);y.extend([q.away_score,q.home_score]);ts.extend([q.kickoff,q.kickoff])
    out=Path('reports/generated');out.mkdir(parents=True,exist_ok=True)
    d=pd.DataFrame(rows)
    if d.empty: raise ValueError('Insufficient completed training games')
    d.to_csv(out/f'baseline_{a.season}_through_w{a.cutoff}.csv',index=False)
    scored=d[d.actual_total.notna()]
    if len(scored): print('Walk-forward games:',len(scored),'MAE:',(scored.projection-scored.actual_total).abs().mean())
if __name__=='__main__':main()
