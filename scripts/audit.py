from pathlib import Path
import pandas as pd

def main():
    d=pd.read_csv('predictions/week13_recorded.csv')
    d=d[d.actual_total.notna()].copy()
    d['target']=d.market_total-3
    d['model_win']=d.actual_total>d.target
    d['original_win']=d.actual_total>d.market_total
    d['selected']=d.rating.ne('PASS')
    d['absolute_error']=(d.revised_total-d.actual_total).abs()
    s=d[d.selected]
    print('Selected games:',len(s),'wins:',s.model_win.sum(),'original wins:',s.original_win.sum())
    print('MAE:',d.absolute_error.mean())
    print('Reported executed lines:',d.loc[d.executed_line.notna(),['matchup','executed_line','actual_total']].to_string(index=False))
    out=Path('reports/generated'); out.mkdir(parents=True,exist_ok=True)
    d.to_csv(out/'week13_audit.csv',index=False)
if __name__=='__main__': main()
