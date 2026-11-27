"""Treino e inferencia semanal por linha, colecao e modelo, sem dados financeiros.

Le raw SQL importado, sem alterar origem. Alvo: unidades vendidas observadas.
Horizontes diretos h1..h4. Validacao temporal, teste retrospectivo e refit final.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import xgboost as xgb

from build_xgboost_dataset import collection_rule, normalized_text

ROOT = Path(__file__).resolve().parents[1]
CATS = ['serie', 'linha']
NUMS = ['ano_colecao', 'idade', 'lag_1', 'lag_2', 'lag_4', 'lag_8',
        'media_4', 'media_8', 'media_13', 'desvio_8', 'frequencia_8',
        'devolucoes', 'mes_alvo', 'semana_alvo', 'ano_alvo', 'horizonte']
FEATURES = CATS + NUMS


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')


def metrics(y, pred):
    y, pred = np.asarray(y, float), np.clip(np.asarray(pred, float), 0, None)
    err = pred-y
    total = float(np.abs(y).sum())
    return dict(mae=float(np.abs(err).mean()), rmse=float(np.sqrt((err**2).mean())),
                wmape_percent=float(100*np.abs(err).sum()/total) if total else None,
                bias_percent=float(100*err.sum()/total) if total else None)


def encode(frame, categories):
    result = frame[FEATURES].copy()
    for col in CATS:
        values = result[col].astype(str)
        result[col] = pd.Categorical(values.where(values.isin(categories[col])), categories=categories[col])
    for col in NUMS:
        result[col] = pd.to_numeric(result[col], errors='coerce')
    return result


def prepare_series(events, level, cut):
    keys = {'modelo': ['serie', 'colecao', 'linha', 'ano_colecao'],
            'colecao': ['colecao', 'linha', 'ano_colecao'], 'linha': ['linha']}[level]
    data = events.groupby(keys+['periodo'], dropna=False)[['vendas', 'devolucoes']].sum().reset_index()
    if level == 'colecao':
        data['serie'] = data.colecao.astype(str)
    elif level == 'linha':
        data['serie'] = data.linha
        data['colecao'] = ''
        data['ano_colecao'] = 0
    parts = []
    for serie, g in data.groupby('serie'):
        dense = g.set_index('periodo').reindex(pd.date_range(g.periodo.min(), cut, freq='W-SUN'))
        dense.index.name = 'periodo'
        for col in ['serie', 'colecao', 'linha', 'ano_colecao']:
            dense[col] = g[col].iloc[0]
        dense[['vendas', 'devolucoes']] = dense[['vendas', 'devolucoes']].fillna(0)
        dense['idade'] = np.arange(len(dense))
        parts.append(dense.reset_index())
    return pd.concat(parts, ignore_index=True).sort_values(['serie', 'periodo'])


def features(series, horizon):
    parts = []
    for _, g in series.groupby('serie', sort=False):
        g = g.copy()
        for lag in [1, 2, 4, 8]:
            g[f'lag_{lag}'] = g.vendas.shift(lag-1)
        for window in [4, 8, 13]:
            g[f'media_{window}'] = g.vendas.rolling(window, min_periods=1).mean()
        g['desvio_8'] = g.vendas.rolling(8, min_periods=2).std()
        g['frequencia_8'] = (g.vendas > 0).rolling(8, min_periods=1).mean()
        g['alvo'] = g.vendas.shift(-horizon)
        g['data_alvo'] = g.periodo + pd.Timedelta(days=7*horizon)
        g['mes_alvo'] = g.data_alvo.dt.month
        g['semana_alvo'] = g.data_alvo.dt.isocalendar().week.astype(int)
        g['ano_alvo'] = g.data_alvo.dt.year
        g['horizonte'] = horizon
        parts.append(g)
    return pd.concat(parts, ignore_index=True)


def read_events(db, output, extraction):
    with closing(sqlite3.connect(db.resolve().as_uri()+'?mode=ro', uri=True)) as c:
        collections = pd.read_sql_query('SELECT CLO_COD codigo,CLO_NOM nome FROM raw_colecao', c)
        products = pd.read_sql_query('SELECT PRO_COD produto,PRO_EMP empresa,PRO_CLO codigo,PRO_MDL modelo,PRO_NOM nome FROM raw_produto', c)
        models = pd.read_sql_query('SELECT MDL_EMP empresa,MDL_COD modelo,MDL_CLO colecao_modelo,MDL_NOM nome_modelo FROM raw_modelo',c)
        products = products.merge(models,on=['empresa','modelo'],how='left',validate='many_to_one')
        known = set(collections.codigo)
        products['origem_categoria'] = 'PRODUTO.PRO_CLO'
        fallback = ~products.codigo.isin(known) & products.colecao_modelo.isin(known)
        products.loc[fallback,'codigo'] = products.loc[fallback,'colecao_modelo']
        products.loc[fallback,'origem_categoria'] = 'MODELO.MDL_CLO'
        if products.duplicated(['empresa', 'produto']).any():
            raise ValueError('Cadastro de produto duplicado na chave empresa/produto')
        duplicates = c.execute('SELECT COUNT(*) FROM (SELECT MOV_COD FROM raw_movimento GROUP BY MOV_COD HAVING COUNT(*)>1)').fetchone()[0]
        if duplicates:
            raise ValueError('MOV_COD nao e unico: necessario resolver chave antes da agregacao')
        rules = []
        for row in collections.itertuples():
            rule = collection_rule(str(row.nome))
            text = normalized_text(str(row.nome))
            status = 'INCLUIDA' if rule else ('EXCLUIDA_FORA_RECORTE' if any(ch.isdigit() for ch in text) or not ('FITNESS' in text or 'VERAO' in text) else 'SEM_ANO_FORA_RECORTE')
            rules.append(dict(codigo=row.codigo, colecao=row.nome, linha=rule[0] if rule else None,
                              ano_colecao=rule[1] if rule else None, status=status))
        catalog = pd.DataFrame(rules)
        catalog.to_csv(output/'categorias_colecoes.csv', index=False, encoding='utf-8-sig')
        mapped = products.merge(catalog, on='codigo', how='left', validate='many_to_one')
        mapped.loc[mapped.status.isna(),'status'] = 'SEM_COLECAO_NA_FONTE'
        missing = mapped[mapped.status == 'SEM_COLECAO_NA_FONTE']
        missing.to_csv(output/'produtos_sem_colecao.csv', index=False, encoding='utf-8-sig')
        mapped.to_csv(output/'categorias_produtos.csv', index=False, encoding='utf-8-sig')
        # CSV e exportacao anterior: serve como evidencia auxiliar, nao substitui
        # silenciosamente o cadastro SQL mais recente.
        csv_path = ROOT/'csv/PRODUTO.csv'
        csv_audit = {}
        if csv_path.is_file():
            old = pd.read_csv(csv_path,usecols=['PRO_EMP','PRO_COD','PRO_CLO'],low_memory=False)
            compare = missing[['empresa','produto']].merge(old,left_on=['empresa','produto'],right_on=['PRO_EMP','PRO_COD'],how='left')
            compare.to_csv(output/'conferencia_sem_colecao_csv.csv',index=False,encoding='utf-8-sig')
            csv_audit = dict(arquivo=str(csv_path),registros=len(old),
                             sem_colecao_sql_com_colecao_no_csv=int(compare.PRO_CLO.isin(known).sum()))
        # Quantidade por grade: nao soma MOI_QTD novamente sobre MOI_Q01..14.
        qty = '+'.join(f'ABS(COALESCE(CAST(i.MOI_Q{j:02d} AS REAL),0))' for j in range(1,15))
        quantity = f'CASE WHEN ({qty})<>0 THEN ({qty}) ELSE ABS(COALESCE(CAST(i.MOI_QTD AS REAL),0)) END'
        sql = f'''SELECT i.MOI_EMP empresa,i.MOI_PRO produto,substr(m.MOV_DTE,1,10) data,
                   m.MOV_OPC operacao, SUM(ABS({quantity})) quantidade
            FROM raw_movimentoitens i JOIN raw_movimento m ON m.MOV_COD=i.MOI_MOV
            WHERE i.MOI_FIL BETWEEN 2 AND 6 AND m.MOV_FIL=i.MOI_FIL AND m.MOV_EMP=i.MOI_EMP
              AND m.MOV_OPC IN (5,12) AND COALESCE(m.MOV_SIT,'')<>'C'
              AND i.MOI_GRD IS NOT NULL AND TRIM(CAST(i.MOI_GRD AS TEXT))<>''
            GROUP BY i.MOI_EMP,i.MOI_PRO,substr(m.MOV_DTE,1,10),m.MOV_OPC'''
        print('Lendo vendas das lojas sem materiais e sem valores financeiros...', flush=True)
        events = pd.read_sql_query(sql, c)
        audit = dict(itens_sem_grade=c.execute("SELECT COUNT(*) FROM raw_movimentoitens WHERE MOI_GRD IS NULL OR TRIM(CAST(MOI_GRD AS TEXT))='' ").fetchone()[0],
                     colecoes=len(catalog), produtos=len(products), produtos_sem_colecao=len(missing))
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='_import_manifest'").fetchone():
            audit['manifesto_fontes'] = pd.read_sql_query("SELECT * FROM _import_manifest WHERE tabela IN ('MOVIMENTO','MOVIMENTOITENS','PRODUTO','MODELO','COLECAO')",c).to_dict('records')
    events['data'] = pd.to_datetime(events.data, errors='coerce')
    audit['eventos_data_invalida'] = int(events.data.isna().sum())
    audit['eventos_apos_extracao'] = int((events.data > extraction).sum())
    events = events[events.data.notna() & (events.data <= extraction)].copy()
    # Domingo anterior a extracao, ou o proprio domingo se o dia ja encerrou.
    available = min(extraction, events.data.max())
    cut = available - pd.Timedelta(days=(available.dayofweek+1)%7)
    events = events[events.data <= cut].merge(mapped.drop(columns='nome'), on=['empresa', 'produto'], how='left', validate='many_to_one')
    excluded = events[events.status != 'INCLUIDA']
    excluded.groupby(['status', 'colecao'], dropna=False).quantidade.sum().reset_index().to_csv(output/'eventos_fora_escopo.csv', index=False, encoding='utf-8-sig')
    audit['quantidade_nao_categorizada'] = float(events.loc[events.status.isna() | (events.status == 'SEM_COLECAO_NA_FONTE'), 'quantidade'].sum())
    audit['categorias_recuperadas_modelo'] = int(fallback.sum())
    audit['conferencia_csv'] = csv_audit
    events = events[events.status == 'INCLUIDA'].copy()
    if events.empty:
        raise ValueError('Nenhuma venda elegivel')
    events['serie'] = ['M:'+str(e)+':'+str(m)+':'+str(cl) if pd.notna(m) and float(m)>0 else 'P:'+str(e)+':'+str(p)+':'+str(cl)
                       for e,m,p,cl in zip(events.empresa,events.modelo,events.produto,events.codigo)]
    events['periodo'] = events.data + pd.to_timedelta((6-events.data.dt.dayofweek)%7, unit='D')
    events['vendas'] = np.where(events.operacao == 5, events.quantidade, 0)
    events['devolucoes'] = np.where(events.operacao == 12, events.quantidade, 0)
    audit.update(corte=str(cut.date()), vendas=float(events.vendas.sum()), devolucoes=float(events.devolucoes.sum()),
                 inicio=str(events.data.min().date()), colecoes_incluidas=int(events.colecao.nunique()),
                 modelos=int(events.serie.nunique()), lojas=[2,3,4,5,6])
    save(output/'auditoria.json', audit)
    return events, cut, audit


def fit_level(events, level, cut, output):
    series = prepare_series(events, level, cut)
    if not np.isclose(series.vendas.sum(),events.vendas.sum()) or not np.isclose(series.devolucoes.sum(),events.devolucoes.sum()):
        raise ValueError('Totais semanais nao conciliam com os eventos')
    series.to_csv(output/f'serie_{level}.csv', index=False, encoding='utf-8-sig')
    results, forecasts, metadata = [], [], []
    test_start = cut-pd.Timedelta(weeks=7)
    validation_end = test_start-pd.Timedelta(weeks=1)
    training_end = validation_end-pd.Timedelta(weeks=12)
    for h in range(1,5):
        data = features(series, h)
        labeled = data[data.alvo.notna()]
        tr = labeled[labeled.data_alvo <= training_end]
        va = labeled[(labeled.data_alvo > training_end)&(labeled.data_alvo <= validation_end)]
        te = labeled[labeled.data_alvo >= test_start]
        if min(len(tr),len(va),len(te)) == 0:
            raise ValueError(f'Divisao temporal vazia: {level} h{h}')
        cats = {col:sorted(tr[col].astype(str).unique().tolist()) for col in CATS}
        params = dict(objective='reg:squarederror', eval_metric='mae', tree_method='hist',
                      enable_categorical=True, learning_rate=.04, max_depth=4,
                      min_child_weight=5, subsample=.85, colsample_bytree=.85,
                      reg_lambda=5, reg_alpha=.1, random_state=42, n_jobs=4)
        model = xgb.XGBRegressor(n_estimators=800, early_stopping_rounds=60, **params)
        model.fit(encode(tr,cats),tr.alvo,eval_set=[(encode(va,cats),va.alvo)], verbose=False)
        def predictions(frame):
            return {'xgboost':np.clip(model.predict(encode(frame,cats)),0,None),
                    'ultima_semana':frame.lag_1.to_numpy(), 'media_4':frame.media_4.to_numpy(),
                    'media_8':frame.media_8.to_numpy(), 'zero':np.zeros(len(frame))}
        vp, tp = predictions(va), predictions(te)
        vm = {name:metrics(va.alvo,pred) for name,pred in vp.items()}
        selected = min(vm, key=lambda name:vm[name]['mae'])
        result = dict(nivel=level,horizonte=h,selecionado_validacao=selected,
                      treino_fim=str(training_end.date()),validacao_fim=str(validation_end.date()),
                      teste_inicio=str(test_start.date()),teste_fim=str(cut.date()),
                      linhas_treino=len(tr),linhas_validacao=len(va),linhas_teste=len(te),
                      validacao=vm,teste={name:metrics(te.alvo,pred) for name,pred in tp.items()},
                      arvores=int(model.best_iteration)+1)
        results.append(result)
        back = te[['serie','colecao','linha','periodo','data_alvo','alvo']].copy()
        for name,pred in tp.items():
            back[name] = pred
        back['selecionado'] = tp[selected]
        back.to_csv(output/f'backtest_{level}_h{h}.csv',index=False,encoding='utf-8-sig')
        # Refit apenas apos congelar a avaliacao. Vocabulario de todo historico conhecido.
        cats_final = {col:sorted(labeled[col].astype(str).unique().tolist()) for col in CATS}
        production = xgb.XGBRegressor(n_estimators=result['arvores'], **params)
        production.fit(encode(labeled,cats_final),labeled.alvo, verbose=False)
        production.save_model(output/f'xgboost_{level}_h{h}.json')
        model.save_model(output/f'avaliacao_{level}_h{h}.json')
        last = data[data.periodo == cut].copy()
        last['previsao_xgboost'] = np.clip(production.predict(encode(last,cats_final)),0,None)
        # Baseline escolhido na validacao permanece a regra de entrega se vencer.
        source = {'ultima_semana':'lag_1','media_4':'media_4','media_8':'media_8'}
        last['previsao_recomendada'] = last.previsao_xgboost if selected=='xgboost' else (0 if selected=='zero' else last[source[selected]])
        last['metodo_recomendado'] = selected
        last['nivel'] = level
        cols = ['nivel','serie','colecao','linha','periodo','data_alvo','horizonte','previsao_xgboost','previsao_recomendada','metodo_recomendado']
        forecasts.append(last[cols])
        metadata.append(dict(nivel=level,horizonte=h,categorias=cats_final,features=FEATURES,
                             metodo_recomendado=selected,arquivo=f'xgboost_{level}_h{h}.json'))
        # Verifica inferencia apos recarregar o JSON, nao so o objeto em memoria.
        loaded = xgb.XGBRegressor()
        loaded.load_model(output/f'xgboost_{level}_h{h}.json')
        np.testing.assert_allclose(np.clip(loaded.predict(encode(last,cats_final)),0,None), last.previsao_xgboost,rtol=1e-6)
        print(f'{level} h{h}: {result["arvores"]} arvores, recomendado={selected}, teste XGB MAE={result["teste"]["xgboost"]["mae"]:.3f}',flush=True)
    return results, pd.concat(forecasts,ignore_index=True), metadata


def infer(directory, series_path, level, output):
    meta = json.loads((directory/'modelos.json').read_text(encoding='utf-8'))
    series = pd.read_csv(series_path, parse_dates=['periodo'])
    cut = series.periodo.max()
    frames = []
    for item in meta:
        if item['nivel'] != level:
            continue
        frame = features(series,item['horizonte'])
        frame = frame[frame.periodo == cut].copy()
        model = xgb.XGBRegressor()
        model.load_model(directory/item['arquivo'])
        frame['previsao_xgboost'] = np.clip(model.predict(encode(frame,item['categorias'])),0,None)
        method = item['metodo_recomendado']
        sources = {'ultima_semana':'lag_1','media_4':'media_4','media_8':'media_8'}
        frame['previsao_recomendada'] = frame.previsao_xgboost if method=='xgboost' else (0 if method=='zero' else frame[sources[method]])
        frames.append(frame[['serie','periodo','data_alvo','horizonte','previsao_xgboost','previsao_recomendada']])
    if not frames:
        raise ValueError('Nivel nao encontrado no pacote')
    pd.concat(frames).to_csv(output,index=False,encoding='utf-8-sig')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db',type=Path,default=ROOT/'database/tcc_demanda_24_09.db')
    parser.add_argument('--extracao',default='2026-09-24')
    parser.add_argument('--output',type=Path)
    parser.add_argument('--inferir',type=Path,help='Diretorio do pacote treinado')
    parser.add_argument('--serie',type=Path)
    parser.add_argument('--nivel',choices=['modelo','colecao','linha'],default='colecao')
    args = parser.parse_args()
    if args.inferir:
        if not args.serie or not args.output:
            parser.error('--inferir exige --serie e --output')
        infer(args.inferir,args.serie,args.nivel,args.output)
        return
    output = args.output or ROOT/'output/demanda_colecoes'/datetime.now().strftime('%Y%m%d_%H%M%S')
    output.mkdir(parents=True,exist_ok=False)
    events,cut,audit = read_events(args.db,output,pd.Timestamp(args.extracao))
    all_results,all_forecasts,all_metadata = [],[],[]
    for level in ['colecao','linha','modelo']:
        results,forecasts,metadata = fit_level(events,level,cut,output)
        all_results.extend(results); all_forecasts.append(forecasts); all_metadata.extend(metadata)
    save(output/'metricas.json',all_results)
    save(output/'modelos.json',all_metadata)
    pd.concat(all_forecasts).to_csv(output/'previsoes.csv',index=False,encoding='utf-8-sig')
    import importlib.metadata
    hashes = {}
    for path in [Path(__file__), args.db]:
        digest = hashlib.sha256()
        with path.open('rb') as handle:
            for chunk in iter(lambda:handle.read(1024*1024),b''):
                digest.update(chunk)
        hashes[str(path.resolve())] = digest.hexdigest()
    save(output/'execucao.json',dict(status='CONCLUIDO',origem=str(args.db.resolve()),corte=str(cut.date()),
         extracao=args.extracao,alvo='vendas brutas observadas em unidades',
         versoes={n:importlib.metadata.version(n) for n in ['pandas','numpy','xgboost']},
         niveis=['colecao','linha','modelo'],horizontes=[1,2,3,4],variaveis=FEATURES,sha256=hashes,
         limitacoes=['Teste retrospectivo: parte do periodo ja foi examinada em experimentos anteriores.',
                     'Nao estima demanda perdida por ruptura sem disponibilidade historica validada.',
                     'Niveis treinados separadamente, totais nao sao reconciliados entre niveis.',
                     'Nao extrapola colecoes futuras sem historico: exige novo cadastro e estrategia de lancamento.',
                     'Cadastro atual pode refletir reclassificacoes retroativas.']))
    print('PACOTE PRONTO:',output,flush=True)


if __name__ == '__main__':
    main()
