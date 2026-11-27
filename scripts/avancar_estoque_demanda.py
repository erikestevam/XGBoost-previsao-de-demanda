"""Auditoria de movimentos e reconstrucao conservadora de estoque, sem editar origem.

Usa somente stdlib. Saldos exportados sem data NAO sao ancoras historicas.
Produz SQLite derivado, relatorio e ZIP; nunca corrige lancamentos no ERP.
"""
import argparse
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import zipfile

from build_xgboost_dataset import collection_rule
from build_local_db import FACTORY_OPERATION_RULES, STORE_OPERATION_RULES

ROOT = Path(__file__).resolve().parents[1]


def ro(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)


def save(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')


def rows(c, sql, params=()):
    cur = c.execute(sql, params)
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur]


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda: f.read(1024*1024), b''):
            h.update(chunk)
    return h.hexdigest()


def classify(branch, operation, item_status, header_status, stock_flag):
    """Retorna classe, fator fisico, venda, devolucao, consignacao e regra.

    Classificacao automatica candidata; nao atesta presenca fisica nem valida ERP.
    V/N/S foi conciliado com acerto consignado no caso Natalia.
    """
    if item_status == 'C' or header_status == 'C':
        return ('CANCELADO', 0, 0, 0, 0, 'cancelamento_item_ou_cabecalho')
    if branch in range(2, 7) and operation == 5:
        if (item_status, header_status, stock_flag) == ('V', 'S', 'N'):
            return ('ACERTO_CONSIGNADO', 0, 1, 0, -1, 'acerto_sem_segunda_baixa')
        if (item_status, header_status, stock_flag) == ('S', 'S', 'P'):
            return ('VENDA', -1, 1, 0, 0, 'venda_normal')
        return ('REVISAR_VENDA', None, None, None, None, 'combinacao_nao_reconhecida')
    if branch in range(2, 7) and operation == 23:
        return ('REVISAR_ACERTO_OP23', None, None, None, None, 'codigo_sem_caso_validado')
    rule = (FACTORY_OPERATION_RULES if branch == 1 else STORE_OPERATION_RULES).get(operation)
    if not rule or branch not in range(1, 7):
        return ('REVISAR_OPERACAO', None, None, None, None, 'operacao_nao_mapeada')
    name, affects, sign = rule[:3]
    expected = ('R', 'R') if operation == 21 else ('D', 'D') if operation == 22 else ('E', 'E') if sign > 0 else ('S', 'S')
    if not affects or (item_status, header_status) != expected or stock_flag != 'P':
        return ('REVISAR_STATUS', None, None, None, None, 'status_ou_indicador_nao_validado')
    returns = int(branch != 1 and operation == 12)
    cons = 1 if operation == 21 else -1 if operation == 22 else 0
    return (name, sign, 0, returns, cons, 'regra_filial_operacao_status')


def build(c, src):
    c.executescript('''
    CREATE TABLE produto_escopo(produto_sk INTEGER PRIMARY KEY,empresa INTEGER,produto INTEGER,
      nome TEXT,colecao TEXT,grupo_id TEXT, UNIQUE(empresa,produto));
    CREATE TABLE variante(empresa INTEGER,produto INTEGER,posicao INTEGER,nome TEXT,
      PRIMARY KEY(empresa,produto,posicao));
    CREATE TABLE movimento_item(item INTEGER PRIMARY KEY,movimento INTEGER,empresa INTEGER,
      produto INTEGER,filial INTEGER,local INTEGER,data TEXT,operacao INTEGER,
      item_status TEXT,mov_status TEXT,indicador_estoque TEXT,documento INTEGER,
      integracao INTEGER,filial_contraparte INTEGER,quantidade REAL,classe TEXT,
      fator_fisico REAL,fator_venda REAL,fator_devolucao REAL,fator_consignacao REAL,
      regra TEXT,anomalia TEXT,mpi INTEGER);
    CREATE TABLE movimento_tamanho(item INTEGER,posicao INTEGER,quantidade REAL,
      efeito_fisico REAL,venda REAL,devolucao REAL,efeito_consignacao REAL,
      PRIMARY KEY(item,posicao));
    CREATE TABLE producao_candidata(item INTEGER PRIMARY KEY,mpi INTEGER,ordem INTEGER,
      parte INTEGER,data TEXT,empresa INTEGER,produto INTEGER,quantidade REAL,
      status TEXT,observacao TEXT);
    CREATE TABLE saldo_exportado_sem_data(empresa INTEGER,produto INTEGER,filial INTEGER,
      local INTEGER,posicao INTEGER,quantidade REAL);
    CREATE TABLE estoque_dia(empresa INTEGER,produto INTEGER,filial INTEGER,local INTEGER,
      posicao INTEGER,data TEXT,estoque REAL,conhecido_em TEXT,evidencia TEXT,
      PRIMARY KEY(empresa,produto,filial,local,posicao,data));
    CREATE TABLE transferencia(mov_saida INTEGER,mov_entrada INTEGER,empresa INTEGER,
      produto INTEGER,posicao INTEGER,origem INTEGER,destino INTEGER,data_saida TEXT,
      data_entrada TEXT,saida REAL,entrada REAL,diferenca REAL,status TEXT);
    ''')
    products = rows(src, 'SELECT * FROM dim_produto WHERE registro_atual=1')
    selected = [p for p in products if p['colecao_nome'] and collection_rule(p['colecao_nome'])]
    for p in selected:
        model = p['modelo_codigo']
        group = f"M:{p['empresa_codigo']}:{model}:{p['colecao_codigo'] if p['colecao_codigo'] is not None else -1}" if model and model > 0 else f"P:{p['empresa_codigo']}:{p['produto_codigo']}:{p['colecao_codigo'] if p['colecao_codigo'] is not None else -1}"
        c.execute('INSERT INTO produto_escopo VALUES (?,?,?,?,?,?)', (p['produto_sk'],p['empresa_codigo'],p['produto_codigo'],p['produto_nome'],p['colecao_nome'],group))
    keys = {(p['empresa_codigo'],p['produto_codigo']) for p in selected}
    for r in src.execute('SELECT empresa_codigo,produto_codigo,tamanho_posicao,tamanho_nome FROM dim_variante'):
        if r[:2] in keys and r[3] and str(r[3]).strip():
            c.execute('INSERT INTO variante VALUES (?,?,?,?)', r)
    variants = {(r[0],r[1],r[2]) for r in c.execute('SELECT empresa,produto,posicao FROM variante')}
    # Enforce source keys before joins: never accept silent row multiplication.
    for table,key in [('raw_movimento','MOV_COD'),('raw_movimentoitens','MOI_COD'),('raw_movimentoproducaoitens','MPI_COD'),('raw_pcpordemproducao','POP_COD,POP_PRT')]:
        if src.execute(f'SELECT 1 FROM {table} GROUP BY {key} HAVING COUNT(*)>1 LIMIT 1').fetchone():
            raise ValueError(f'Chave duplicada na origem: {table}.{key}')
    mpi = {r['MPI_COD']:r for r in rows(src, 'SELECT MPI_COD,MPI_POP,MPI_PRT,MPI_EMP,MPI_SIT,MPI_QTD,'+','.join(f'MPI_Q{i:02}' for i in range(1,15))+' FROM raw_movimentoproducaoitens')}
    orders = {(r['POP_COD'],r['POP_PRT']):r for r in rows(src, 'SELECT POP_COD,POP_PRT,POP_EMP,POP_PRO FROM raw_pcpordemproducao')}
    columns = ['MOI_COD','MOI_MOV','MOI_EMP','MOI_PRO','MOI_FIL','MOI_LCD','MOI_DTE','MOI_QTD','MOI_SIT','MOI_ETQ','MOI_MPI'] + [f'MOI_Q{i:02}' for i in range(1,15)]
    mcolumns = ['MOV_COD','MOV_EMP','MOV_FIL','MOV_DTE','MOV_OPC','MOV_SIT','MOV_SEQ','MOV_INT','MOV_FID']
    cur = src.execute('SELECT '+','.join('i.'+x for x in columns)+','+','.join('m.'+x for x in mcolumns)+' FROM raw_movimentoitens i LEFT JOIN raw_movimento m ON m.MOV_COD=i.MOI_MOV')
    names = [d[0] for d in cur.description]
    for raw in cur:
        r = dict(zip(names,raw))
        if (r['MOI_EMP'],r['MOI_PRO']) not in keys or r['MOI_FIL'] not in range(1,7):
            continue
        qty = float(r['MOI_QTD'] or 0)
        sizes = [float(r[f'MOI_Q{i:02}'] or 0) for i in range(1,15)]
        name,physical,sale,ret,cons,rule = classify(r['MOI_FIL'],r['MOV_OPC'],r['MOI_SIT'],r['MOV_SIT'],r['MOI_ETQ'])
        issues = []
        if r['MOV_COD'] is None: issues.append('SEM_CABECALHO')
        if r['MOI_EMP'] != r['MOV_EMP'] or r['MOI_FIL'] != r['MOV_FIL']: issues.append('CHAVE_CABECALHO_DIVERGENTE')
        if not all(math.isfinite(q) and q >= 0 for q in [qty]+sizes): issues.append('QUANTIDADE_INVALIDA')
        if not math.isclose(sum(sizes),qty,abs_tol=1e-6): issues.append('GRADE_DIVERGE_TOTAL')
        if any(q and (r['MOI_EMP'],r['MOI_PRO'],i) not in variants for i,q in enumerate(sizes,1)): issues.append('TAMANHO_NAO_MAPEADO')
        try:
            day = date.fromisoformat(str(r['MOV_DTE'])[:10]).isoformat()
        except ValueError:
            day = None; issues.append('DATA_INVALIDA')
        if issues: physical=sale=ret=cons=None
        c.execute('INSERT INTO movimento_item VALUES ('+','.join('?' for _ in range(23))+')',
          (r['MOI_COD'],r['MOI_MOV'],r['MOI_EMP'],r['MOI_PRO'],r['MOI_FIL'],r['MOI_LCD'],day,r['MOV_OPC'],r['MOI_SIT'],r['MOV_SIT'],r['MOI_ETQ'],r['MOV_SEQ'],r['MOV_INT'],r['MOV_FID'],qty,name,physical,sale,ret,cons,rule,';'.join(issues),r['MOI_MPI']))
        for i,q in enumerate(sizes,1):
            if q:
                c.execute('INSERT INTO movimento_tamanho VALUES (?,?,?,?,?,?,?)', (r['MOI_COD'],i,q,*[None if f is None else q*f for f in (physical,sale,ret,cons)]))
        if name == 'PRODUCAO_ENTRADA' and physical == 1:
            prod = mpi.get(r['MOI_MPI']); order = orders.get((prod['MPI_POP'],prod['MPI_PRT'])) if prod else None
            linked = bool(prod and order and prod['MPI_SIT']=='E' and prod['MPI_EMP']==r['MOI_EMP']==order['POP_EMP'] and order['POP_PRO']==r['MOI_PRO'] and math.isclose(float(prod['MPI_QTD']),qty,abs_tol=1e-6) and all(math.isclose(float(prod[f'MPI_Q{i:02}'] or 0),q,abs_tol=1e-6) for i,q in enumerate(sizes,1)))
            c.execute('INSERT INTO producao_candidata VALUES (?,?,?,?,?,?,?,?,?,?)', (r['MOI_COD'],r['MOI_MPI'],prod['MPI_POP'] if prod else None,prod['MPI_PRT'] if prod else None,day,r['MOI_EMP'],r['MOI_PRO'],qty,'VINCULO_CONCILIADO' if linked else 'REVISAR_VINCULO','Entrada registrada; vinculo nao comprova disponibilidade fisica ou completude historica'))
    cur = src.execute('SELECT PRL_EMP,PRL_PRO,PRL_FIL,PRL_LCD,'+','.join(f'PRL_Q{i:02}' for i in range(1,15))+' FROM raw_produtolocal')
    for r in cur:
        if r[:2] in keys and r[2] in range(1,7):
            for pos,q in enumerate(r[4:],1):
                if (r[0],r[1],pos) in variants:
                    c.execute('INSERT INTO saldo_exportado_sem_data VALUES (?,?,?,?,?,?)', (*r[:4],pos,q))
    c.executescript('''
    CREATE INDEX movimento_chave_data ON movimento_item(empresa,produto,filial,local,data);
    CREATE INDEX movimento_mov ON movimento_item(movimento);
    CREATE VIEW vw_efeitos_diarios AS SELECT empresa,produto,filial,local,posicao,data,
      CASE WHEN SUM(efeito_fisico IS NULL)>0 THEN NULL ELSE SUM(efeito_fisico) END variacao,
      SUM(venda) venda,SUM(devolucao) devolucao,SUM(efeito_consignacao) variacao_consignada,
      SUM(efeito_fisico IS NULL) pendencias
      FROM movimento_item JOIN movimento_tamanho USING(item) GROUP BY 1,2,3,4,5,6;
    CREATE VIEW vw_variacao_acumulada AS SELECT *,
      CASE WHEN SUM(pendencias) OVER w=0 THEN SUM(variacao) OVER w END variacao_desde_inicio_export,
      NULL estoque_absoluto_sem_ancora
      FROM vw_efeitos_diarios WINDOW w AS (PARTITION BY empresa,produto,filial,local,posicao ORDER BY data);
    ''')
    c.commit()


def reconcile_transfers(c):
    items = rows(c, '''SELECT m.*,t.posicao,t.quantidade qtd FROM movimento_item m
      JOIN movimento_tamanho t USING(item) WHERE classe IN ('TRANSFERENCIA_ENTRADA','TRANSFERENCIA_SAIDA') AND fator_fisico IS NOT NULL''')
    outs = defaultdict(list); ins = defaultdict(list)
    for r in items:
        key = (r['movimento'],r['empresa'],r['produto'],r['posicao'])
        (outs if r['classe']=='TRANSFERENCIA_SAIDA' else ins)[key].append(r)
    candidates = defaultdict(list)
    for key, group in ins.items():
        r = group[0]
        out_key = (r['integracao'],r['empresa'],r['produto'],r['posicao'])
        if out_key in outs:
            o = outs[out_key][0]
            if o['filial']==r['filial_contraparte'] and o['filial_contraparte']==r['filial']:
                candidates[out_key].append(key)
    used = set()
    for key, group in outs.items():
        o = group[0]; matches = candidates[key]
        matched = len(matches)==1
        incoming = ins[matches[0]] if matched else []
        i = incoming[0] if incoming else None
        qout = sum(r['qtd'] for r in group); qin = sum(r['qtd'] for r in incoming) if i else None
        status = 'SEM_ENTRADA_VINCULADA' if not matches else 'VINCULO_AMBIGUO' if not matched else 'CONCILIADA' if math.isclose(qout,qin,abs_tol=1e-6) else 'GRADE_QUANTIDADE_DIVERGENTE'
        if i and i['data']<o['data']: status='DATA_ENTRADA_ANTERIOR_SAIDA'
        if i: used.add(matches[0])
        c.execute('INSERT INTO transferencia VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)', (o['movimento'],i['movimento'] if i else None,o['empresa'],o['produto'],o['posicao'],o['filial'],o['filial_contraparte'],o['data'],i['data'] if i else None,qout,qin,qout-qin if i else None,status))
    for key, group in ins.items():
        if key not in used:
            i=group[0]
            c.execute('INSERT INTO transferencia VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)', (None,i['movimento'],i['empresa'],i['produto'],i['posicao'],i['filial_contraparte'],i['filial'],None,i['data'],None,sum(r['qtd'] for r in group),None,'ENTRADA_SEM_SAIDA_CONCILIADA'))
    c.commit()


def reconstruct(c, anchors, cutoff):
    """Ancora e fechamento do dia; propaga so para frente e com cobertura atestada.

    saldo_inicio desconhecido nunca recebe zero. Reservas/disponibilidade fisica
    precisam de validacao adicional; este produto e estoque contabil reconstruido.
    """
    report=[]
    for a in anchors:
        if a.get('validado') is not True: continue
        for field in ('evidencia','conhecido_em','data','cobertura_ate'):
            if not a.get(field): raise ValueError('Ancora sem '+field)
        if a.get('movimentos_completos') is not True or a.get('todos_locais_incluidos') is not True:
            raise ValueError('Ancora exige cobertura e total de locais comprovados')
        start=date.fromisoformat(a['data']); end=date.fromisoformat(a['cobertura_ate']); known=date.fromisoformat(a['conhecido_em'])
        if known<start: raise ValueError('Saldo de fechamento nao pode ser conhecido antes de sua data')
        if end<start or end>date.fromisoformat(cutoff): raise ValueError('Cobertura fora do corte da origem')
        amount=float(a['saldo'])
        if not math.isfinite(amount) or amount<0: raise ValueError('Saldo da ancora invalido')
        key=tuple(int(a[k]) for k in ('empresa','produto','filial','local','posicao'))
        if not c.execute('SELECT 1 FROM variante WHERE empresa=? AND produto=? AND posicao=?',(key[0],key[1],key[4])).fetchone(): raise ValueError('Ancora fora do escopo/grade')
        if key[2] not in range(1,7): raise ValueError('Filial invalida')
        # If a movement has a broken grade, block the whole product/local interval.
        invalid=c.execute('''SELECT 1 FROM movimento_item WHERE empresa=? AND produto=? AND filial=? AND local=?
          AND (data IS NULL OR (data>? AND data<=? AND (anomalia<>'' OR fator_fisico IS NULL))) LIMIT 1''', (*key[:4],str(start),str(end))).fetchone()
        if invalid:
            report.append({'chave':key,'status':'BLOQUEADO_MOVIMENTO_NAO_CLASSIFICADO'});continue
        effects={r['data']:r['variacao'] for r in rows(c,'''SELECT * FROM vw_efeitos_diarios WHERE empresa=? AND produto=? AND filial=? AND local=? AND posicao=? AND data>? AND data<=?''',(*key,str(start),str(end)))}
        batch=[]; current=start
        while current<=end:
            if current>start: amount+=effects.get(str(current),0)
            if amount < -1e-6:
                batch=[];report.append({'chave':key,'status':'BLOQUEADO_SALDO_NEGATIVO','data':str(current)});break
            batch.append((*key,str(current),amount,str(max(current,known)),a['evidencia']))
            current+=timedelta(days=1)
        c.executemany('INSERT INTO estoque_dia VALUES (?,?,?,?,?,?,?,?,?)',batch)
        if batch:report.append({'chave':key,'status':'RECONSTRUIDO','dias':len(batch)})
    c.executescript('''
    CREATE VIEW vw_estoque_modelo_dia AS
    WITH esperado AS (SELECT p.grupo_id,COUNT(*)*5 n FROM produto_escopo p JOIN variante v USING(empresa,produto) GROUP BY p.grupo_id),
    por_sku AS (SELECT p.grupo_id,e.empresa,e.produto,e.filial,e.posicao,e.data,
      SUM(e.estoque) estoque,MAX(e.conhecido_em) conhecido_em
      FROM estoque_dia e JOIN produto_escopo p USING(empresa,produto)
      WHERE e.filial BETWEEN 2 AND 6 GROUP BY 1,2,3,4,5,6)
    SELECT d.grupo_id,d.data,COUNT(*) registros,e.n esperados,
      SUM(d.estoque) estoque_parcial,
      CASE WHEN COUNT(*)=e.n THEN SUM(d.estoque) END estoque_completo,
      COUNT(DISTINCT CASE WHEN d.estoque>0 THEN d.filial END) lojas_com_estoque,
      MAX(d.conhecido_em) conhecido_em
      FROM por_sku d JOIN esperado e USING(grupo_id) GROUP BY 1,2;
    ''')
    c.commit();return report


def report(c, source, config, anchors):
    return {'origem':str(source.resolve()),'escopo':'Fitness >=2023; Verao >=22-23; matriz 1 e lojas 2 a 6',
      'corte_movimentos':rows(c,'SELECT MIN(data) inicio,MAX(data) fim FROM movimento_item')[0],
      'produtos':c.execute('SELECT COUNT(*) FROM produto_escopo').fetchone()[0],
      'itens':c.execute('SELECT COUNT(*) FROM movimento_item').fetchone()[0],
      'classificacao':rows(c,'SELECT filial,classe,item_status,mov_status,indicador_estoque,COUNT(*) itens,SUM(quantidade) quantidade FROM movimento_item GROUP BY 1,2,3,4,5'),
      'anomalias':rows(c,"SELECT anomalia,COUNT(*) itens FROM movimento_item WHERE anomalia<>'' GROUP BY anomalia"),
      'nao_classificados':c.execute('SELECT COUNT(*) FROM movimento_item WHERE fator_fisico IS NULL').fetchone()[0],
      'transferencias':rows(c,'SELECT status,COUNT(*) linhas_grade,SUM(saida) saidas,SUM(entrada) entradas FROM transferencia GROUP BY status'),
      'producao':rows(c,'SELECT status,COUNT(*) entradas,SUM(quantidade) quantidade FROM producao_candidata GROUP BY status'),
      'mpi_reutilizado':rows(c,'SELECT mpi,COUNT(*) itens FROM producao_candidata WHERE mpi IS NOT NULL GROUP BY mpi HAVING COUNT(*)>1'),
      'ancoras':anchors,
      'estoque_dias':c.execute('SELECT COUNT(*) FROM estoque_dia').fetchone()[0],
      'modelo_dias_completos':c.execute('SELECT COUNT(*) FROM vw_estoque_modelo_dia WHERE estoque_completo IS NOT NULL').fetchone()[0],
      'observacoes_usuario':config.get('ocorrencias',[]),
      'limites':['Variacao acumulada nao e estoque absoluto.',
        'Saldo exportado nao possui data de referencia comprovada e nao foi usado como ancora.',
        'Conciliação de transferencia e documental, nao comprovante de envio/recebimento fisico.',
        'Nao foram corrigidas automaticamente operacoes ou quantidades do ERP.',
        'Producao candidata e conciliacao de vinculos, nao validacao global de producao concluida.',
        'Estoque contabil nao comprova ausencia de reservas ou disponibilidade durante todo o dia.']}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',type=Path,default=ROOT/'database/tcc_demanda_01_09.db')
    p.add_argument('--config',type=Path,default=ROOT/'database/validacao_estoque.json')
    p.add_argument('--output-root',type=Path,default=ROOT/'output/estoque')
    args=p.parse_args()
    if not args.db.is_file():p.error('Origem inexistente')
    config=json.loads(args.config.read_text(encoding='utf-8'))
    output=args.output_root/datetime.now().strftime('%Y%m%d_%H%M%S_%f');output.mkdir(parents=True,exist_ok=False)
    before=digest(args.db)
    print('Classificando movimentos; origem somente leitura...',flush=True)
    with ro(args.db) as src,sqlite3.connect(output/'auditoria_estoque.db') as c:
        build(c,src)
        print('Conciliando transferencias por vinculo, filial e grade...',flush=True)
        reconcile_transfers(c)
        cutoff=c.execute('SELECT MAX(data) FROM movimento_item').fetchone()[0]
        result=reconstruct(c,config.get('ancoras',[]),cutoff)
        audit=report(c,args.db,config,result)
        audit['sqlite_integridade']=c.execute('PRAGMA integrity_check').fetchone()[0]
        audit['origem_preservada_sha256']=before==digest(args.db)
        audit['sha256_origem']=before
        if not audit['origem_preservada_sha256']:raise RuntimeError('Origem mudou durante a auditoria')
        audit['status']='AUDITORIA_CONCLUIDA_SEM_ESTOQUE_HISTORICO_VALIDADO' if not audit['modelo_dias_completos'] else 'AUDITORIA_CONCLUIDA_AVALIAR_COBERTURA_TEMPORAL'
        save(output/'auditoria.json',audit)
        lines=['# Auditoria de estoque e demanda','',f"Status: {audit['status']}",'',
          f"Produtos: {audit['produtos']}. Itens: {audit['itens']}. Corte: {cutoff}.",
          f"Itens sem efeito fisico classificado: {audit['nao_classificados']}.",
          f"Dias de estoque reconstruidos: {audit['estoque_dias']}. Modelo-dias completos: {audit['modelo_dias_completos']}.",'',
          '## Proximas entradas necessarias','',
          '1. Export atualizado e completo, incluindo cancelamento/regularizacao da transferencia G se houver.',
          '2. Saldo inicial por produto, tamanho, filial e local, com data, evidencia e cobertura de movimentos.',
          '3. Confirmacao do prazo de producao/transporte antes de mudar o horizonte de previsao.','',
          '## Limites','']+['- '+s for s in audit['limites']]
        (output/'RELATORIO.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    with zipfile.ZipFile(output/'resultados_estoque_para_enviar.zip','w',zipfile.ZIP_DEFLATED) as z:
        for name in ['RELATORIO.md','auditoria.json']:z.write(output/name,name)
    print('Resultado:',output,flush=True)
    print('Status:',audit['status'],flush=True)


if __name__=='__main__':main()
