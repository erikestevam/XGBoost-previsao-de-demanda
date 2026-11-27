"""Prepara features de estoque causal e treina SOMENTE apos passar pelos requisitos.

Nao substitui o experimento anterior. Consulta bancos SQLite diretamente.
O novo teste comeca depois do teste ja examinado no experimento de 09/09.
"""
import argparse
from datetime import date, datetime
import json
import math
from pathlib import Path
import sqlite3
import zipfile

from avancar_estoque_demanda import ROOT, ro, rows, save


BASE = ['grupo_id','mes','semana','ano','lag_1','lag_2','lag_4','lag_8',
        'media_4','media_8','devolucoes_lag_1','lojas_com_venda_lag_1','preco_lag_1','idade_semanas']
STOCK = ['estoque_fim_origem','lojas_estoque_origem','estoque_medio_7d','fracao_dias_estoque_zero_7d']


def create_features(c, validation_start, test_start):
    c.executescript('''
    CREATE INDEX idx_estoque_grupo_data ON estoque_modelo(grupo_id,data);
    CREATE TABLE features AS
    SELECT b.*,
      CASE WHEN s.conhecido_em<=b.origem THEN s.estoque_completo END estoque_fim_origem,
      CASE WHEN s.conhecido_em<=b.origem AND s.estoque_completo IS NOT NULL THEN s.lojas_com_estoque END lojas_estoque_origem,
      (SELECT CASE WHEN COUNT(*)=7 THEN AVG(h.estoque_completo) END FROM estoque_modelo h
        WHERE h.grupo_id=b.grupo_id AND h.data BETWEEN date(b.origem,'-6 days') AND b.origem
        AND h.estoque_completo IS NOT NULL AND h.conhecido_em<=b.origem) estoque_medio_7d,
      (SELECT CASE WHEN COUNT(*)=7 THEN AVG(h.estoque_completo=0) END FROM estoque_modelo h
        WHERE h.grupo_id=b.grupo_id AND h.data BETWEEN date(b.origem,'-6 days') AND b.origem
        AND h.estoque_completo IS NOT NULL AND h.conhecido_em<=b.origem) fracao_dias_estoque_zero_7d
    FROM base b LEFT JOIN estoque_modelo s ON s.grupo_id=b.grupo_id AND s.data=b.origem;
    ALTER TABLE features ADD COLUMN conjunto_novo TEXT;
    ''')
    c.execute('''UPDATE features SET conjunto_novo=CASE WHEN alvo IS NULL THEN 'predicao'
      WHEN target_periodo<? THEN 'treino' WHEN target_periodo<? THEN 'validacao' ELSE 'teste' END''',
      (validation_start,test_start))
    c.executescript('''
    CREATE VIEW vw_xgb_empresa_estoque AS SELECT * FROM features;
    CREATE VIEW vw_xgb_empresa_estoque_treino AS SELECT * FROM features WHERE conjunto_novo='treino';
    CREATE VIEW vw_xgb_empresa_estoque_validacao AS SELECT * FROM features WHERE conjunto_novo='validacao';
    CREATE VIEW vw_xgb_empresa_estoque_teste AS SELECT * FROM features WHERE conjunto_novo='teste';
    CREATE VIEW vw_xgb_empresa_estoque_previsao AS SELECT * FROM features WHERE conjunto_novo='predicao';
    ''')
    c.commit()


def readiness(c, minimum):
    splits = rows(c, '''SELECT conjunto_novo conjunto,COUNT(*) linhas,MIN(target_periodo) inicio,
      MAX(target_periodo) fim,SUM(estoque_fim_origem IS NOT NULL) linhas_estoque,
      COUNT(DISTINCT estoque_fim_origem) valores_estoque,SUM(alvo) vendas
      FROM features GROUP BY conjunto_novo''')
    index={r['conjunto']:r for r in splits}; blockers=[]
    for split in ['treino','validacao','teste']:
        r=index.get(split)
        if not r: blockers.append('SEM_PERIODO_'+split.upper());continue
        if r['linhas_estoque']<minimum: blockers.append('ESTOQUE_INSUFICIENTE_'+split.upper())
        if not r['vendas']: blockers.append('SEM_VENDAS_POSITIVAS_'+split.upper())
    if index.get('treino',{}).get('valores_estoque',0)<2: blockers.append('ESTOQUE_SEM_VARIACAO_NO_TREINO')
    return {'divisoes':splits,'bloqueios':blockers,'minimo_registros_estoque_por_conjunto':minimum,
      'aviso':'Minimo e requisito de execucao, nao prova de validade estatistica. Nulos e zeros reais preservados.'}


def train(c, output, args):
    import numpy as np
    import pandas as pd
    import xgboost as xgb
    from train_xgboost import train_direct, metric_values, booster_importance
    frames={s:pd.read_sql_query('SELECT * FROM features WHERE conjunto_novo=? ORDER BY target_periodo,grupo_id',c,params=(s,)) for s in ('treino','validacao','teste','predicao')}
    # Do not feed target, identifiers of the split, or future stock to the model.
    vocabulary={}
    for name in ['grupo_id','mes','semana']:
        cats=sorted(frames['treino'][name].astype(str).unique().tolist());vocabulary[name]=cats
        for f in frames.values():f[name]=pd.Categorical(f[name].astype(str),categories=cats)
    save(output/'categorias.json',vocabulary)
    usable=[col for col in STOCK if frames['treino'][col].notna().any()]
    metrics={'validacao':{},'teste':{},'features_estoque':usable,
      'alvo':'vendas brutas semanais, cinco lojas, modelo/colecao',
      'avaliacao':'h1 rolling; sem ajuste pelo teste; comparacao com e sem estoque nos mesmos registros',
      'planejamento':'NAO_APROVADO_PARA_PRODUCAO'}
    predictions={s:{} for s in ('validacao','teste','predicao')}
    for method,cols in [('xgboost_sem_estoque',BASE),('xgboost_com_estoque',BASE+usable)]:
        model=train_direct(xgb,args,frames['treino'][cols],frames['treino'].alvo,frames['validacao'][cols],frames['validacao'].alvo)
        model.save_model(output/(method+'.json'))
        save(output/(method+'_importancia.json'),booster_importance(model,method))
        for s in predictions:
            if not frames[s].empty:predictions[s][method]=np.clip(model.predict(frames[s][cols]),0,None)
    c.execute('CREATE TABLE previsoes(grupo_id TEXT,periodo TEXT,conjunto TEXT,metodo TEXT,previsto REAL,observado REAL)')
    for s,preds in predictions.items():
        f=frames[s]
        if f.empty:continue
        preds.update(zero=np.zeros(len(f)),ultima_semana=f.lag_1.to_numpy(float),media_4=f.media_4.to_numpy(float))
        for name,pred in preds.items():
            if s!='predicao':
                values=metric_values(np,f.alvo,pred)
                metrics[s][name]={k:v if math.isfinite(v) else None for k,v in values.items()}
            # Retrieve IDs from SQL, not encoded categories (unseen groups become NaN).
            ids=c.execute('SELECT grupo_id,target_periodo,alvo FROM features WHERE conjunto_novo=? ORDER BY target_periodo,grupo_id',(s,)).fetchall()
            c.executemany('INSERT INTO previsoes VALUES (?,?,?,?,?,?)',[(r[0],r[1],s,name,float(p),r[2]) for r,p in zip(ids,pred,strict=True)])
    metrics['selecionado_validacao']=min(metrics['validacao'],key=lambda name:metrics['validacao'][name]['mae'])
    metrics['criterio']='MAE de validacao incluindo todas as referencias, definido antes de abrir o novo teste'
    metrics['cobertura']=rows(c,'SELECT conjunto_novo conjunto,COUNT(*) linhas,SUM(estoque_fim_origem IS NOT NULL) com_estoque FROM features GROUP BY 1')
    c.commit();save(output/'metricas.json',metrics)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--empresa-db',type=Path,default=ROOT/'output/empresa/20260909_152820_993413/experimento_empresa.db')
    p.add_argument('--estoque-db',type=Path,required=True)
    p.add_argument('--output-root',type=Path,default=ROOT/'output/empresa_estoque')
    p.add_argument('--validacao-inicio',type=date.fromisoformat,default=date(2026,5,3))
    p.add_argument('--teste-inicio',type=date.fromisoformat,default=date(2026,8,30))
    p.add_argument('--min-registros-estoque',type=int,default=30)
    p.add_argument('--treinar',action='store_true')
    p.add_argument('--n-estimators',type=int,default=500)
    args=p.parse_args()
    if not args.empresa_db.is_file() or not args.estoque_db.is_file():p.error('Banco de entrada inexistente')
    if args.validacao_inicio>=args.teste_inicio or args.min_registros_estoque<1 or args.n_estimators<1:p.error('Parametros invalidos')
    if args.teste_inicio<=date(2026,8,23):p.error('Novo teste deve ser posterior ao teste ja examinado (23/08/2026)')
    args.n_jobs=4;args.learning_rate=.05;args.max_depth=6;args.early_stopping_rounds=50;args.random_state=42
    output=args.output_root/datetime.now().strftime('%Y%m%d_%H%M%S_%f');output.mkdir(parents=True,exist_ok=False)
    result={'status':'PREPARANDO','empresa_db':str(args.empresa_db.resolve()),'estoque_db':str(args.estoque_db.resolve())}
    try:
        with sqlite3.connect(output/'dataset_estoque.db') as c,ro(args.empresa_db) as source,ro(args.estoque_db) as inventory:
            cur=source.execute('SELECT * FROM vw_emp_features')
            names=[d[0] for d in cur.description]
            types={n:'TEXT' if n in ('grupo_id','origem','target_periodo') else 'REAL' for n in names}
            c.execute('CREATE TABLE base('+','.join('"'+n+'" '+types[n] for n in names)+')')
            c.executemany('INSERT INTO base VALUES ('+','.join('?' for _ in names)+')',cur)
            c.execute('CREATE TABLE estoque_modelo(grupo_id TEXT,data TEXT,estoque_completo REAL,lojas_com_estoque INTEGER,conhecido_em TEXT,PRIMARY KEY(grupo_id,data))')
            c.executemany('INSERT INTO estoque_modelo VALUES (?,?,?,?,?)',inventory.execute('SELECT grupo_id,data,estoque_completo,lojas_com_estoque,conhecido_em FROM vw_estoque_modelo_dia'))
            # Every feature row predicts the next week; duplicates or gaps abort.
            if c.execute("SELECT 1 FROM base WHERE target_periodo<>date(origem,'+7 days') LIMIT 1").fetchone():raise ValueError('Horizonte diferente de h1')
            if c.execute('SELECT 1 FROM base GROUP BY grupo_id,origem HAVING COUNT(*)>1 LIMIT 1').fetchone():raise ValueError('Serie duplicada')
            create_features(c,str(args.validacao_inicio),str(args.teste_inicio))
            result.update(readiness(c,args.min_registros_estoque))
            if result['bloqueios']:result['status']='TREINO_BLOQUEADO_POR_DADOS'
            elif args.treinar:
                train(c,output,args);result['status']='TREINO_CONCLUIDO_SEM_APROVACAO_OPERACIONAL'
            else:result['status']='DATASET_PRONTO_TREINO_NAO_SOLICITADO'
            result['integridade']=c.execute('PRAGMA integrity_check').fetchone()[0]
    except Exception as e:
        result['status']='ERRO';result['erro']=str(e)
        raise
    finally:
        save(output/'prontidao.json',result)
        with zipfile.ZipFile(output/'resultados_empresa_estoque_para_enviar.zip','w',zipfile.ZIP_DEFLATED) as z:
            for name in ['prontidao.json','metricas.json']:
                if (output/name).exists():z.write(output/name,name)
        print('Resultado:',output,'\nStatus:',result['status'],flush=True)
        for block in result.get('bloqueios',[]):print('-',block)


if __name__=='__main__':main()
