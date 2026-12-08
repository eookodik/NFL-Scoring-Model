"""Generate Excel report and grade frozen forecasts using independent final scores."""
import argparse
from pathlib import Path
import numpy as np
import pandas as pd
from advanced import grade

def main():
    p=argparse.ArgumentParser(); p.add_argument('--season',type=int,required=True); p.add_argument('--cutoff',type=int,required=True); a=p.parse_args()
    out=Path('reports/generated')
    d=pd.read_csv(out/'advanced_predictions.csv')
    s=pd.read_csv(f'data/raw/schedule_{a.season}.csv')
    finals=s.loc[s.home_score.notna()&s.away_score.notna(),['game_id','home_score','away_score']].copy()
    finals['observed_total']=finals.home_score+finals.away_score
    f=d[d.week.eq(a.cutoff+1)].merge(finals,on='game_id',how='left')
    f['actual_total']=f.observed_total
    f['error']=f.projection-f.actual_total
    f['target_halfpoint_lower']=np.floor(f.target-.5)+.5
    f['target_halfpoint_upper']=np.ceil(f.target-.5)+.5
    f['lower_result']=np.where(f.observed_total.isna()|f.target.isna(),'UNAVAILABLE',np.where(f.observed_total>f.target_halfpoint_lower,'WIN','LOSS'))
    f['upper_result']=np.where(f.observed_total.isna()|f.target.isna(),'UNAVAILABLE',np.where(f.observed_total>f.target_halfpoint_upper,'WIN','LOSS'))
    # Do not misrepresent postgame reconstruction as a timestamped prospective forecast.
    f['forecast_status']='retrospective week-frozen reconstruction; not prospectively archived'
    f.to_csv(out/'next_week_validation.csv',index=False)
    hist=d[d.actual_total.notna()].copy()
    thresholds=[]
    for name,g in hist.groupby('version'):
        for margin in [0,3,5,8]:
            h=g[g.consensus_total.notna() & ((g.projection-g.target)>=margin)]
            delta=h.actual_total-h.target
            w=(delta>0).sum(); l=(delta<0).sum()
            thresholds.append(dict(version=name,margin=margin,n=len(h),wins=w,losses=l,pushes=(delta==0).sum(),hit_rate=w/(w+l) if w+l else np.nan))
    t=pd.DataFrame(thresholds)
    t.to_csv(out/'threshold_audit.csv',index=False)
    # Empirical score residual distribution from earlier completed weeks only.
    for k,g in f.groupby('version'):
        h=hist[hist.version.eq(k)]
        if h.empty: continue
        residual=h.actual_total-h.projection
        for i,row in g.iterrows():
            if pd.notna(row.target):
                f.loc[i,'empirical_over_frequency']=(row.projection+residual>row.target).mean()
            for side in ['away','home']:
                hs=h.merge(finals,on='game_id',how='inner')
                e=hs[side+'_score']-hs[side+'_projection']
                for n in [20,25,30,35]:
                    f.loc[i,f'{side}_atleast_{n}']=(row[side+'_projection']+e>=n).mean()
    f.to_csv(out/'next_week_validation.csv',index=False)
    m=pd.DataFrame([dict(version=k,**grade(g)) for k,g in f.groupby('version') if g.actual_total.notna().any()])
    m.to_csv(out/'next_week_metrics.csv',index=False)
    with pd.ExcelWriter(out/f'NFL_model_{a.season}_W{a.cutoff}.xlsx',engine='openpyxl') as w:
        for title,df in [('Model comparison',pd.read_csv(out/'model_comparison.csv')),('Historical predictions',d),('Next week validation',f),('Threshold audit',t),('Team game features',pd.read_csv(out/'team_game_features.csv')),('Recorded W13',pd.read_csv(out/'week13_audit.csv'))]:
            df.to_excel(w,sheet_name=title,index=False)
            ws=w.sheets[title];ws.freeze_panes='A2';ws.auto_filter.ref=ws.dimensions
        for title,filename in [('Game script predictions','game_script_predictions.csv'),('Game script comparison','game_script_comparison.csv'),('Game script risk bands','game_script_risk_bands.csv'),('Second half team states','game_script_team_states.csv')]:
            if (out/filename).exists():
                pd.read_csv(out/filename).to_excel(w,sheet_name=title,index=False)
                ws=w.sheets[title];ws.freeze_panes='A2';ws.auto_filter.ref=ws.dimensions
    print('Next week retrospective validation:'); print(m.to_string(index=False))
    print('Excel report generated; empirical frequencies are not calibrated probabilities')
if __name__=='__main__':main()
