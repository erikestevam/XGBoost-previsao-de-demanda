"""Experimento independente: modelo/colecao x semana, cinco lojas somadas.

Entrada e saida analitica em SQLite. Nunca escreve no banco de origem.
Complementos sao opcionais e somente dados explicitamente validados sao usados.
"""
import argparse
import importlib.metadata
import json
import math
import sqlite3
import sys
import traceback
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

from executar_experimento import ROOT, audit, query, run_step
from train_xgboost import metric_values, train_direct, booster_importance


COMPLEMENTOS = """
CREATE TABLE IF NOT EXISTS disponibilidade_dia (
 empresa_codigo INTEGER NOT NULL, produto_codigo INTEGER NOT NULL,
 filial_codigo INTEGER NOT NULL CHECK(filial_codigo BETWEEN 2 AND 6),
 data TEXT NOT NULL, estoque_vendavel REAL NOT NULL CHECK(estoque_vendavel>=0),
 validado INTEGER NOT NULL DEFAULT 0 CHECK(validado IN (0,1)),
 PRIMARY KEY(empresa_codigo,produto_codigo,filial_codigo,data));
CREATE TABLE IF NOT EXISTS producao_concluida (
 lote_id TEXT NOT NULL, empresa_codigo INTEGER NOT NULL, produto_codigo INTEGER NOT NULL,
 data_conclusao TEXT NOT NULL, quantidade REAL NOT NULL CHECK(quantidade>=0),
 validado INTEGER NOT NULL DEFAULT 0 CHECK(validado IN (0,1)),
 PRIMARY KEY(lote_id,empresa_codigo,produto_codigo));
CREATE TABLE IF NOT EXISTS saldo_planejamento (
 grupo_id TEXT NOT NULL, data_referencia TEXT NOT NULL,
 estoque_utilizavel REAL NOT NULL CHECK(estoque_utilizavel>=0),
 producao_programada REAL NOT NULL CHECK(producao_programada>=0),
 estoque_seguranca REAL NOT NULL CHECK(estoque_seguranca>=0),
 horizonte_dias INTEGER NOT NULL CHECK(horizonte_dias>0),
 validado INTEGER NOT NULL DEFAULT 0 CHECK(validado IN (0,1)),
 PRIMARY KEY(grupo_id,data_referencia));
"""


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")


def read_only(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def aggregate(c, train_end="2025-12-31", val_end="2026-04-30", test_start="2026-08-30"):
    """Usa fatos auditados. Densifica ate corte GLOBAL, sem usar ultima venda futura.

    Sem disponibilidade historica validada, zeros continuam sendo vendas observadas.
    Nao usa situacao atual para decidir encerrar uma serie historica.
    """
    c.executescript("""
    CREATE TABLE emp_mapa AS
    SELECT p.produto_sk,p.empresa_codigo,p.produto_codigo,p.produto_nome,
      p.modelo_codigo,p.colecao_codigo,p.colecao_nome,p.grupo_codigo,
      CASE WHEN p.modelo_codigo IS NOT NULL AND p.modelo_codigo>0
        THEN 'M:'||p.empresa_codigo||':'||p.modelo_codigo||':'||COALESCE(p.colecao_codigo,-1)
        ELSE 'P:'||p.empresa_codigo||':'||p.produto_codigo||':'||COALESCE(p.colecao_codigo,-1)
      END grupo_id
    FROM dim_produto p JOIN cfg_colecao_modelo cc
      ON cc.colecao_nome=p.colecao_nome AND cc.ativa=1;
    CREATE UNIQUE INDEX emp_mapa_pk ON emp_mapa(produto_sk);
    CREATE TABLE emp_eventos AS
    SELECT m.grupo_id,t.fim_semana periodo,SUM(f.quantidade_vendida) vendas,
      SUM(f.quantidade_devolvida) devolucoes,
      SUM(CASE WHEN f.quantidade_vendida>0 THEN f.valor_bruto ELSE 0 END) receita,
      COUNT(DISTINCT CASE WHEN f.quantidade_vendida>0 THEN f.filial_sk END) lojas_com_venda
    FROM fato_venda_item f JOIN emp_mapa m USING(produto_sk)
    JOIN dim_tempo t USING(tempo_sk)
    JOIN dim_filial fi USING(filial_sk)
    WHERE fi.filial_codigo IN (2,3,4,5,6)
    GROUP BY m.grupo_id,t.fim_semana;
    CREATE UNIQUE INDEX emp_eventos_pk ON emp_eventos(grupo_id,periodo);
    CREATE TABLE emp_semanas AS
    WITH RECURSIVE limites AS (
      SELECT grupo_id,MIN(periodo) inicio FROM emp_eventos GROUP BY grupo_id
    ), calendario(grupo_id,periodo,inicio) AS (
      SELECT grupo_id,inicio,inicio FROM limites
      UNION ALL SELECT grupo_id,date(periodo,'+7 days'),inicio FROM calendario
      WHERE periodo<(SELECT MAX(periodo) FROM fato_demanda_periodo)
    )
    SELECT d.grupo_id,d.periodo,COALESCE(e.vendas,0) vendas,
      COALESCE(e.devolucoes,0) devolucoes,COALESCE(e.lojas_com_venda,0) lojas_com_venda,
      CASE WHEN e.vendas>0 THEN e.receita/e.vendas END preco,
      CAST((julianday(d.periodo)-julianday(d.inicio))/7 AS INTEGER) idade_semanas
    FROM calendario d LEFT JOIN emp_eventos e USING(grupo_id,periodo);
    CREATE UNIQUE INDEX emp_semanas_pk ON emp_semanas(grupo_id,periodo);
    CREATE VIEW vw_emp_features AS
    SELECT grupo_id,periodo origem,date(periodo,'+7 days') target_periodo,
      vendas lag_1,LAG(vendas,1) OVER w lag_2,LAG(vendas,3) OVER w lag_4,
      LAG(vendas,7) OVER w lag_8,
      AVG(vendas) OVER (PARTITION BY grupo_id ORDER BY periodo ROWS BETWEEN 3 PRECEDING AND CURRENT ROW) media_4,
      AVG(vendas) OVER (PARTITION BY grupo_id ORDER BY periodo ROWS BETWEEN 7 PRECEDING AND CURRENT ROW) media_8,
      devolucoes devolucoes_lag_1,lojas_com_venda lojas_com_venda_lag_1,
      preco preco_lag_1,idade_semanas,
      CAST(strftime('%m',date(periodo,'+7 days')) AS INTEGER) mes,
      CAST(strftime('%W',date(periodo,'+7 days')) AS INTEGER) semana,
      CAST(strftime('%Y',date(periodo,'+7 days')) AS INTEGER) ano,
      LEAD(vendas) OVER w alvo
    FROM emp_semanas WINDOW w AS (PARTITION BY grupo_id ORDER BY periodo);
    """)
    # Dates parsed by CLI before interpolation; not arbitrary SQL input.
    c.executescript(f"""
    CREATE VIEW vw_emp_dataset AS SELECT *,CASE
      WHEN target_periodo<='{train_end}' THEN 'treino'
      WHEN target_periodo<='{val_end}' THEN 'validacao'
      WHEN target_periodo<'{test_start}' THEN 'desenvolvimento' ELSE 'teste_final' END conjunto
    FROM vw_emp_features WHERE alvo IS NOT NULL;
    CREATE VIEW vw_emp_previsao AS SELECT * FROM vw_emp_features
      WHERE origem=(SELECT MAX(periodo) FROM emp_semanas);
    """)
    c.commit()


def diagnostics(c, output):
    totals = query(c, "SELECT SUM(vendas) vendas,SUM(devolucoes) devolucoes FROM emp_semanas")[0]
    source = query(c, "SELECT SUM(quantidade_vendida) vendas,SUM(quantidade_devolvida) devolucoes FROM fato_venda_item")[0]
    if any(not math.isclose(totals[k], source[k], abs_tol=1e-6) for k in totals):
        raise ValueError("Agregacao nao concilia vendas/devolucoes")
    result = {"totais": totals,
      "antes_sku_loja": query(c, "SELECT COUNT(*) linhas,SUM(quantidade_vendida=0) zeros FROM fato_demanda_periodo"),
      "depois_modelo_empresa": query(c, "SELECT COUNT(*) linhas,SUM(vendas=0) zeros,COUNT(DISTINCT grupo_id) grupos FROM emp_semanas"),
      "divisoes": query(c, "SELECT conjunto,COUNT(*) linhas,MIN(target_periodo) inicio,MAX(target_periodo) fim,SUM(alvo=0) zeros FROM vw_emp_dataset GROUP BY conjunto"),
      "grupos_sem_modelo": c.execute("SELECT COUNT(DISTINCT grupo_id) FROM emp_mapa WHERE grupo_id LIKE 'P:%'").fetchone()[0],
      "primeiras_semanas_fora_alvo": query(c, "SELECT SUM(s.vendas) vendas FROM emp_semanas s WHERE idade_semanas=0"),
      "pendencias": ["Sem garantia de disponibilidade: zero significa ausencia de venda registrada, nao de procura.",
       "Cadastro atual de modelo/colecao pode conter alteracoes retroativas.",
       "Series iniciam no primeiro evento: primeiras semanas e produtos nunca vendidos nao sao alvos previstos.",
       "Agregacao pode esconder ruptura de uma cor/tamanho mesmo com outras variantes em estoque.",
       "Comparacao de zeros tambem muda a regra de fim da serie: novo calendario vai ate o corte global.",
       "Nao ha atribuicao de vendas por lote; tempo ate vender tudo por lote nao e calculado."]}
    for key in ('antes_sku_loja','depois_modelo_empresa','divisoes'):
        for row in result[key]:
            row['zeros_percent']=100*row['zeros']/row['linhas'] if row['linhas'] else None
    candidates = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND (name LIKE '%produc%' OR name LIKE '%estoq%' OR name='raw_produtofilial')")]
    result["inventario_fontes_nao_validadas"] = {n: {"linhas": c.execute('SELECT COUNT(*) FROM "'+n+'"').fetchone()[0],
      "colunas": [r[1] for r in c.execute('PRAGMA table_info("'+n+'")')]} for n in candidates}
    result["fontes_nao_validadas_aviso"] = "Existencia de registros nao valida significado, saldo ou quantidade concluida. Nenhuma reconstrucao automatica de estoque feita."
    save(output / "auditoria_empresa.json", result)
    return result


def import_complements(c, source):
    c.executescript(COMPLEMENTOS)
    if not source.is_file():
        return
    with read_only(source) as src:
        for table in ("disponibilidade_dia", "producao_concluida", "saldo_planejamento"):
            cols = [r[1] for r in c.execute(f'PRAGMA table_info({table})')]
            rows = src.execute(f"SELECT {','.join(cols)} FROM {table} WHERE validado=1").fetchall()
            # Valid ISO dates and finite, nonnegative quantities, even if input DB bypassed CHECKs.
            for row in rows:
                for col, value in zip(cols, row):
                    if col.startswith('data'):
                        if date.fromisoformat(value).isoformat() != value:
                            raise ValueError(f"Data nao canonica em {table}: {value}")
                    if col in ('quantidade','estoque_vendavel','estoque_utilizavel','producao_programada','estoque_seguranca'):
                        if value is None or not math.isfinite(float(value)) or float(value)<0:
                            raise ValueError(f"Quantidade invalida em {table}.{col}")
            c.executemany(f"INSERT INTO {table} VALUES ({','.join('?' for _ in cols)})", rows)
    c.commit()


def complements_report(c, output):
    # Cor-level stock summed across sizes: indicates any availability, not full assortment.
    c.executescript("""
    CREATE VIEW vw_emp_disponibilidade AS
    WITH mapa AS (SELECT DISTINCT empresa_codigo,produto_codigo,grupo_id FROM emp_mapa),
    esperado AS (SELECT grupo_id,COUNT(*)*5 n FROM mapa GROUP BY grupo_id)
    SELECT m.grupo_id,d.data,COUNT(*) registros,e.n registros_esperados,
      SUM(d.estoque_vendavel) estoque_parcial,
      CASE WHEN COUNT(*)=e.n THEN SUM(d.estoque_vendavel) END estoque_completo,
      COUNT(DISTINCT CASE WHEN d.estoque_vendavel>0 THEN d.filial_codigo END) lojas_com_estoque
    FROM disponibilidade_dia d JOIN mapa m USING(empresa_codigo,produto_codigo)
    JOIN esperado e USING(grupo_id) WHERE d.validado=1 GROUP BY m.grupo_id,d.data;
    CREATE VIEW vw_emp_producao AS
    SELECT m.grupo_id,p.data_conclusao,SUM(p.quantidade) quantidade
    FROM producao_concluida p JOIN
      (SELECT DISTINCT empresa_codigo,produto_codigo,grupo_id FROM emp_mapa) m
      USING(empresa_codigo,produto_codigo)
    WHERE p.validado=1 GROUP BY m.grupo_id,p.data_conclusao;
    CREATE VIEW vw_emp_escoamento AS
    SELECT grupo_id,COUNT(*) semanas_observadas,SUM(vendas) vendas,SUM(devolucoes) devolucoes,
      SUM(vendas>0) semanas_com_venda,AVG(vendas) vendas_por_semana,
      MIN(CASE WHEN vendas>0 THEN periodo END) primeira_semana_venda,
      MAX(CASE WHEN vendas>0 THEN periodo END) ultima_semana_venda
    FROM emp_semanas GROUP BY grupo_id;
    """)
    report = {"complementos_validados": {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
      for t in ("disponibilidade_dia", "producao_concluida", "saldo_planejamento")},
      "disponibilidade": query(c, "SELECT COUNT(*) produto_dias,SUM(estoque_completo IS NOT NULL) completos,SUM(estoque_completo=0) esgotados FROM vw_emp_disponibilidade"),
      "aviso": "Complementos usados apenas para auditoria e planejamento. Nao sao features deste primeiro experimento. Nao se infere estoque historico de saldo atual nem venda por lote.",
      "pendencias": ["Validar mapeamento de ordens concluidas, cancelamentos e movimentos ERP.",
       "Exportar disponibilidade diaria por produto-cor e loja, somando tamanhos, incluindo zeros explicitos.",
       "Confirmar prazo de producao e abastecimento. Planejamento implementado somente para horizonte de 7 dias."]}
    report['codigos_sem_mapeamento'] = {
      t: c.execute(f'''SELECT COUNT(*) FROM {t} d WHERE NOT EXISTS
        (SELECT 1 FROM emp_mapa m WHERE m.empresa_codigo=d.empresa_codigo
         AND m.produto_codigo=d.produto_codigo)''').fetchone()[0]
      for t in ('disponibilidade_dia','producao_concluida')}
    report['grupos_planejamento_sem_mapeamento']=c.execute('''SELECT COUNT(*) FROM saldo_planejamento d
      WHERE NOT EXISTS (SELECT 1 FROM emp_mapa m WHERE m.grupo_id=d.grupo_id)''').fetchone()[0]
    save(output / "disponibilidade_producao.json", report)


CATEGORICAL = ['grupo_id', 'mes', 'semana']
NUMERIC = ['ano','lag_1','lag_2','lag_4','lag_8','media_4','media_8',
           'devolucoes_lag_1','lojas_com_venda_lag_1','preco_lag_1','idade_semanas']


def encode(pd, frames):
    vocabulary = {}
    for col in CATEGORICAL:
        cats = sorted(frames['treino'][col].astype(str).unique().tolist())
        vocabulary[col] = cats
        for f in frames.values():
            values = f[col].astype(str)
            f[col] = pd.Categorical(values.where(values.isin(cats)), categories=cats)
    return {k: f[CATEGORICAL+NUMERIC] for k,f in frames.items()}, vocabulary


def train(c, output, args):
    import numpy as np
    import pandas as pd
    import xgboost as xgb
    frames = {k: pd.read_sql_query("SELECT * FROM vw_emp_dataset WHERE conjunto=? ORDER BY target_periodo,grupo_id",c,params=(k,))
              for k in ('treino','validacao','desenvolvimento','teste_final')}
    frames['predicao'] = pd.read_sql_query('SELECT * FROM vw_emp_previsao ORDER BY grupo_id',c)
    if any(frames[k].empty for k in ('treino','validacao','teste_final')) or frames['predicao'].empty:
        raise ValueError("Treino, validacao, teste final ou previsao vazios")
    colecoes = pd.read_sql_query('SELECT grupo_id,MIN(colecao_nome) colecao_nome FROM emp_mapa GROUP BY grupo_id',c)
    for f in frames.values():
        f.reset_index(drop=True,inplace=True)
        f['colecao_nome'] = f['grupo_id'].map(dict(zip(colecoes.grupo_id,colecoes.colecao_nome)))
    ids = {k: f[['grupo_id','target_periodo']].copy() for k,f in frames.items()}
    # A primeira avaliação escolhe apenas entre modelos com os dados pré-corte.
    pre = {k: frames[k].copy() for k in ('treino','validacao')}
    x_pre, vocabulary_pre = encode(pd, pre)
    print('Treinando XGBoost direto por modelo/colecao...', flush=True)
    selection_model = train_direct(xgb,args,x_pre['treino'],frames['treino'].alvo,x_pre['validacao'],frames['validacao'].alvo)
    predictions = {}
    metrics = {'alvo':'vendas brutas semanais, lojas 2 a 6, modelo/colecao',
      'avaliacao':'holdout temporal final, sem ajuste com seus resultados',
      'features': CATEGORICAL+NUMERIC, 'validacao':{},'teste_final':{}}
    for split in ('validacao',):
        f=frames[split]
        predictions[split] = {'zero':np.zeros(len(f)), 'ultima_semana':f.lag_1.to_numpy(),
          'media_4':f.media_4.to_numpy(), 'xgboost':np.clip(selection_model.predict(x_pre[split]),0,None)}
        for name,pred in predictions[split].items():
            values=metric_values(np,f.alvo,pred)
            metrics[split][name]={k:v if math.isfinite(v) else None for k,v in values.items()}
    selected=min(metrics['validacao'],key=lambda n: metrics['validacao'][n]['mae'])
    metrics['selecionado_validacao_incluindo_baselines']=selected
    metrics['criterio']='menor MAE na validacao; teste final nao participa da selecao'
    metrics['selecao_xgboost_melhor_iteracao']=int(selection_model.best_iteration)
    # Reajuste final em todo o histórico anterior ao teste, com número de árvores congelado.
    fit = pd.concat([frames[k] for k in ('treino','validacao','desenvolvimento')],ignore_index=True)
    rounds = int(selection_model.best_iteration)+1
    cats = {col: sorted(fit[col].astype(str).unique().tolist()) for col in CATEGORICAL}
    def encoded(frame):
        out=frame.copy()
        for col in CATEGORICAL:
            vals=out[col].astype(str)
            out[col]=pd.Categorical(vals.where(vals.isin(cats[col])),categories=cats[col])
        return out[CATEGORICAL+NUMERIC]
    x_fit=encoded(fit)
    model=xgb.XGBRegressor(objective='reg:squarederror',eval_metric='mae',n_estimators=rounds,
      learning_rate=args.learning_rate,max_depth=args.max_depth,min_child_weight=5,subsample=.8,
      colsample_bytree=.8,reg_alpha=.1,reg_lambda=1.,tree_method='hist',enable_categorical=True,
      max_cat_to_onehot=16,n_jobs=args.n_jobs,random_state=args.random_state)
    model.fit(x_fit,fit.alvo,verbose=False)
    model.save_model(output / 'modelo_empresa.json')
    save(output / 'categorias.json',cats)
    test=frames['teste_final']
    predictions['teste_final']={'zero':np.zeros(len(test)),'ultima_semana':test.lag_1.to_numpy(),
      'media_4':test.media_4.to_numpy(),'xgboost':np.clip(model.predict(encoded(test)),0,None)}
    for name,pred in predictions['teste_final'].items():
        values=metric_values(np,test.alvo,pred)
        metrics['teste_final'][name]={k:v if math.isfinite(v) else None for k,v in values.items()}
    metrics['teste_final'].update({'inicio':str(args.teste_inicio),'fim':str(test.target_periodo.max()),
      'linhas':int(len(test)),'grupos':int(test.grupo_id.nunique()),'vendas_observadas':float(test.alvo.sum())})
    metrics['grupos_novos_no_ajuste_final']=int(len(set(test.grupo_id)-set(fit.grupo_id)))
    metrics['tamanho_treino_final']=int(len(fit))
    metrics['arvores_modelo_final']=rounds
    metrics['aviso_previa_exposicao']='Totais agregados e número de linhas do intervalo de teste já constavam do relatório de extração; métricas de erro deste holdout não foram usadas para ajuste.'
    save(output/'metrics_empresa.json',metrics)
    save(output/'importancia_empresa.json',booster_importance(model,'xgboost'))
    c.execute('CREATE TABLE emp_previsoes (grupo_id TEXT,periodo TEXT,conjunto TEXT,metodo TEXT,previsto REAL,observado REAL,PRIMARY KEY(grupo_id,periodo,conjunto,metodo))')
    pred_frame=frames['predicao']
    pred_x=encoded(pred_frame)
    predictions['predicao']={'zero':np.zeros(len(pred_frame)),'ultima_semana':pred_frame.lag_1.to_numpy(),
      'media_4':pred_frame.media_4.to_numpy(),'xgboost':np.clip(model.predict(pred_x),0,None)}
    for split in ('teste_final','predicao'):
        for name,pred in predictions[split].items():
            observed=frames[split].alvo.to_numpy() if split=='teste_final' else [None]*len(pred)
            c.executemany('INSERT INTO emp_previsoes VALUES (?,?,?,?,?,?)',
              [(row.grupo_id,row.target_periodo,split,name,float(p),None if y is None else float(y))
               for row,p,y in zip(ids[split].itertuples(index=False),pred,observed,strict=True)])
    c.commit()
    save(output/'resumo_previsoes.json',query(c,'SELECT conjunto,metodo,COUNT(*) linhas,MIN(periodo) inicio,MAX(periodo) fim,SUM(previsto) previsto,SUM(observado) observado FROM emp_previsoes GROUP BY conjunto,metodo'))
    save(output/'erros_por_produto.json',query(c,"SELECT grupo_id,COUNT(*) semanas,SUM(observado) observado,SUM(previsto) previsto,AVG(ABS(previsto-observado)) mae FROM emp_previsoes WHERE conjunto='teste_final' AND metodo='"+selected+"' GROUP BY grupo_id ORDER BY mae DESC"))
    # Quadro de subgrupos do holdout: coleção, grupo inédito/conhecido e volume histórico.
    hist=fit.groupby('grupo_id').alvo.sum().to_dict()
    cutoff=float(np.median([v for v in hist.values() if v>0])) if any(v>0 for v in hist.values()) else 0
    test=test.copy(); test['volume_historico']=test.grupo_id.map(hist).fillna(0)
    test['faixa_volume']=np.where(test.volume_historico==0,'sem_venda_pre_teste',np.where(test.volume_historico<=cutoff,'baixo','alto'))
    test['grupo_novo']=~test.grupo_id.isin(fit.grupo_id)
    subgroup=[]
    for dimension in ('colecao_nome','faixa_volume','grupo_novo'):
        for key,part in test.groupby(dimension,dropna=False):
            ix=part.index.to_numpy()
            for method,pred in predictions['teste_final'].items():
                v=metric_values(np,part.alvo.to_numpy(),pred[ix])
                subgroup.append({'dimensao':dimension,'grupo':str(key),'metodo':method,'linhas':int(len(part)),
                  'grupos':int(part.grupo_id.nunique()),'vendas_observadas':float(part.alvo.sum()),
                  **{k:(val if math.isfinite(val) else None) for k,val in v.items()}})
    save(output/'subgrupos_teste_final.json',{'mediana_vendas_historicas_grupos_positivos':cutoff,
      'definicao':'baixo <= mediana; alto > mediana; sem_venda_pre_teste = soma anterior igual a zero', 'resultados':subgroup})
    return selected


def plan_quantity(pred, balance, origin, target, today):
    if target < today.isoformat() or origin > today.isoformat():
        return None, 'PREVISAO_FORA_DA_SEMANA_ATUAL_OU_SEGUINTE'
    if balance is None:
        return None, 'SEM_SALDO_VALIDADO_NA_ORIGEM'
    if balance['horizonte_dias'] != 7:
        return None, 'HORIZONTE_DIFERENTE_DE_7_DIAS'
    if balance['data_referencia'] != origin:
        return None, 'SALDO_NAO_CORRESPONDE_A_ORIGEM'
    return max(0,math.ceil(pred+balance['estoque_seguranca']-balance['estoque_utilizavel']-balance['producao_programada'])), 'CENARIO_NAO_ORDEM_DE_PRODUCAO'


def planning(c, output, selected):
    c.execute('CREATE TABLE emp_planejamento (grupo_id TEXT,periodo TEXT,previsao REAL,quantidade_cenario INTEGER,status TEXT)')
    rows=query(c,"SELECT * FROM emp_previsoes WHERE conjunto='predicao' AND metodo='"+selected+"'")
    for row in rows:
        origin=(date.fromisoformat(row['periodo'])-timedelta(days=7)).isoformat()
        cur=c.execute('SELECT * FROM saldo_planejamento WHERE grupo_id=? AND data_referencia=? AND validado=1',(row['grupo_id'],origin))
        data=cur.fetchone()
        balance=dict(zip([d[0] for d in cur.description],data)) if data else None
        amount,status=plan_quantity(row['previsto'],balance,origin,row['periodo'],date.today())
        c.execute('INSERT INTO emp_planejamento VALUES (?,?,?,?,?)',(row['grupo_id'],row['periodo'],row['previsto'],amount,status))
    c.commit()
    save(output/'planejamento_resumo.json',query(c,'SELECT status,COUNT(*) produtos,SUM(quantidade_cenario) quantidade FROM emp_planejamento GROUP BY status'))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',type=Path,default=ROOT/'database/tcc_demanda_01_09.db')
    p.add_argument('--complementos',type=Path,default=ROOT/'database/complementos_empresa.db')
    p.add_argument('--inicializar-complementos',action='store_true')
    p.add_argument('--dry-run',action='store_true')
    p.add_argument('--somente-base',action='store_true')
    p.add_argument('--treino-fim',type=date.fromisoformat,default=date(2025,12,31))
    p.add_argument('--validacao-fim',type=date.fromisoformat,default=date(2026,4,30))
    p.add_argument('--teste-inicio',type=date.fromisoformat,default=date(2026,8,30))
    p.add_argument('--n-estimators',type=int,default=500)
    p.add_argument('--n-jobs',type=int,default=4)
    p.add_argument('--output-root',type=Path,default=ROOT/'output/empresa')
    args=p.parse_args()
    if args.complementos.resolve()==args.db.resolve():
        p.error('O banco complementar deve ser diferente da origem')
    if args.inicializar_complementos:
        args.complementos.parent.mkdir(parents=True,exist_ok=True)
        with sqlite3.connect(args.complementos) as c:c.executescript(COMPLEMENTOS)
        print('Tabelas criadas sem apagar registros:',args.complementos)
        return
    if not args.db.is_file():p.error('Banco de origem inexistente')
    if args.n_estimators<1 or args.n_jobs<1 or not args.treino_fim<args.validacao_fim<args.teste_inicio:
        p.error('Parametros invalidos')
    versions={}
    if not args.somente_base:
        try:versions={n:importlib.metadata.version(n) for n in ('pandas','numpy','xgboost','scikit-learn')}
        except importlib.metadata.PackageNotFoundError as e:p.error(f'Instale requirements-xgboost.txt; falta {e.name}')
    with read_only(args.db) as c:
        required={'dim_produto','fato_venda_item','fato_demanda_periodo','vw_venda_classificada'}
        objects={r[0] for r in c.execute('SELECT name FROM sqlite_master')}
        if required-objects:p.error('Banco nao preparado pelo fluxo anterior')
        if 'emp_semanas' in objects:p.error('Use o banco de origem, nao uma saida do experimento empresa')
    if args.dry_run:
        print('Banco e ambiente conferidos. Nenhum arquivo criado.',versions)
        return
    args.learning_rate=.05;args.max_depth=6;args.early_stopping_rounds=50;args.random_state=42
    output=args.output_root/datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    output.mkdir(parents=True,exist_ok=False)
    db=output/'experimento_empresa.db'
    status={'status':'EXECUTANDO','origem':str(args.db.resolve()),'versoes':versions,
      'parametros':{k:str(v) if isinstance(v,(Path,date)) else v for k,v in vars(args).items()}}
    try:
        print('Copiando origem, sem altera-la...',flush=True)
        with read_only(args.db) as src,sqlite3.connect(db) as dst:src.backup(dst)
        base=[sys.executable,'-X','utf8','-u',str(ROOT/'scripts/build_xgboost_dataset.py'),
          '--db',str(db),'--replace','--no-backup','--treino-fim',str(args.treino_fim),'--validacao-fim',str(args.validacao_fim)]
        run_step('01_preparacao',base,output)
        audit(db,output)
        with sqlite3.connect(db) as c:
            print('Agregando empresa e auditando fontes...',flush=True)
            aggregate(c,str(args.treino_fim),str(args.validacao_fim),str(args.teste_inicio))
            holdout=query(c,"SELECT MIN(target_periodo) inicio,MAX(target_periodo) fim,COUNT(*) linhas,SUM(alvo) vendas FROM vw_emp_dataset WHERE conjunto='teste_final'")
            if not holdout or holdout[0]['inicio'] != args.teste_inicio.isoformat() or not holdout[0]['linhas']:
                raise ValueError(f"Holdout nao inicia no corte definido ou esta vazio: {holdout}")
            status['teste_final']=holdout[0]
            diagnostics(c,output)
            import_complements(c,args.complementos)
            complements_report(c,output)
            if not args.somente_base:
                selected=train(c,output,args)
                planning(c,output,selected)
        status['status']='BASE_PRONTA_SEM_TREINO' if args.somente_base else 'CONCLUIDO'
    except Exception:
        status['status']='ERRO'
        status['erro']=traceback.format_exc()
        print(status['erro'],flush=True)
    finally:
        save(output/'execucao_empresa.json',status)
        names=['execucao_empresa.json','auditoria.json','auditoria_empresa.json','disponibilidade_producao.json',
          'metrics_empresa.json','importancia_empresa.json','resumo_previsoes.json','erros_por_produto.json','subgrupos_teste_final.json',
          'planejamento_resumo.json','01_preparacao.log']
        archive=output/'resultados_empresa_para_enviar.zip'
        with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as z:
            for n in names:
                if (output/n).is_file():z.write(output/n,n)
        print('STATUS:',status['status'],'\nEnvie:',archive,flush=True)
    if status['status']=='ERRO':raise SystemExit(1)


if __name__=='__main__':main()
