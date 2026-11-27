"""Audita o pacote final e reproduz todas as previsoes com modelos em disco."""
import argparse
import json
from pathlib import Path
import tempfile
import numpy as np
import pandas as pd
from treinar_demanda_colecoes import infer, metrics, FEATURES


def verify(directory):
    execution=json.loads((directory/'execucao.json').read_text(encoding='utf-8'))
    audit=json.loads((directory/'auditoria.json').read_text(encoding='utf-8'))
    models=json.loads((directory/'modelos.json').read_text(encoding='utf-8'))
    metric_rows=json.loads((directory/'metricas.json').read_text(encoding='utf-8'))
    forecast=pd.read_csv(directory/'previsoes.csv')
    expected={(level,h) for level in ['colecao','linha','modelo'] for h in range(1,5)}
    assert {(x['nivel'],x['horizonte']) for x in models}==expected
    assert {(x['nivel'],x['horizonte']) for x in metric_rows}==expected
    assert len(models)==12 and len(metric_rows)==12
    assert execution['status']=='CONCLUIDO'
    assert execution['variaveis']==FEATURES
    assert not any(word in ' '.join(FEATURES) for word in ['preco','receita','custo','desconto'])
    assert not forecast.duplicated(['nivel','serie','horizonte']).any()
    assert np.isfinite(forecast[['previsao_xgboost','previsao_recomendada']].to_numpy()).all()
    assert (forecast[['previsao_xgboost','previsao_recomendada']]>=0).all().all()
    assert (pd.to_datetime(forecast.data_alvo)-pd.to_datetime(forecast.periodo)).dt.days.eq(7*forecast.horizonte).all()
    with tempfile.TemporaryDirectory() as tmp:
        for level in ['colecao','linha','modelo']:
            series=pd.read_csv(directory/f'serie_{level}.csv')
            assert np.isclose(series.vendas.sum(),audit['vendas'])
            assert np.isclose(series.devolucoes.sum(),audit['devolucoes'])
            assert series.periodo.max()==audit['corte']
            assert not series.duplicated(['serie','periodo']).any()
            for _,g in series.groupby('serie'):
                dates=pd.to_datetime(g.periodo).sort_values()
                assert dates.diff().dropna().eq(pd.Timedelta(days=7)).all()
            generated=Path(tmp)/f'{level}.csv'
            infer(directory,directory/f'serie_{level}.csv',level,generated)
            actual=pd.read_csv(generated).sort_values(['serie','horizonte']).reset_index(drop=True)
            reference=forecast[forecast.nivel==level].sort_values(['serie','horizonte']).reset_index(drop=True)
            assert len(actual)==len(reference)==series.serie.nunique()*4
            for col in ['previsao_xgboost','previsao_recomendada']:
                np.testing.assert_allclose(actual[col],reference[col],rtol=1e-6,atol=1e-6)
            for h in range(1,5):
                assert (directory/f'xgboost_{level}_h{h}.json').is_file()
                assert (directory/f'avaliacao_{level}_h{h}.json').is_file()
                back=pd.read_csv(directory/f'backtest_{level}_h{h}.csv')
                assert (pd.to_datetime(back.data_alvo)>pd.to_datetime(back.periodo)).all()
                assert np.isfinite(back[['alvo','xgboost','selecionado']].to_numpy()).all()
                assert set(back.data_alvo).issubset(set(series.periodo))
                evidence=next(x for x in metric_rows if x['nivel']==level and x['horizonte']==h)
                assert evidence['selecionado_validacao']==min(evidence['validacao'],key=lambda k:evidence['validacao'][k]['mae'])
                assert len(back)==evidence['linhas_teste']
                for method,recorded in evidence['teste'].items():
                    recomputed=metrics(back.alvo,back[method])
                    for key,value in recorded.items():
                        if value is None:
                            assert recomputed[key] is None
                        else:
                            np.testing.assert_allclose(recomputed[key],value,rtol=1e-5,atol=1e-5)
    summary=dict(status='VERIFICADO',modelos=12,previsoes=len(forecast),
                 corte=audit['corte'],niveis=sorted(forecast.nivel.unique()),
                 testes=['conciliacao','series_densas','horizontes','sem_duplicatas',
                         'valores_finitos_nao_negativos','recarga_e_inferencia_todos_modelos',
                         'metricas_recalculadas','selecao_somente_validacao','sem_features_financeiras'])
    (directory/'verificacao.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(summary,ensure_ascii=False,indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pacote',type=Path)
    verify(parser.parse_args().pacote)
