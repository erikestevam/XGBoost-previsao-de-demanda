"""Confere extrato do Top Natalia sem alterar a planilha ou misturar cortes de dados."""
import argparse
from collections import defaultdict
from datetime import datetime
import math
from pathlib import Path
from avancar_estoque_demanda import ROOT, ro, rows, save, digest


def audit(workbook, database):
    from openpyxl import load_workbook
    before=digest(workbook)
    w=load_workbook(workbook,read_only=True,data_only=True)
    sheet=w.worksheets[0]
    ledger=list(sheet.values); w.close()
    if ledger[0][0]!='Data' or ledger[0][40]!='Sequencial' or ledger[0][41]!='Filial':
        raise ValueError('Layout do extrato diferente do esperado')
    if any(float(ledger[1][i] or 0)!=0 for i in [7]+list(range(9,23))):
        raise ValueError('Saldo anterior nao zero: revisar ancoragem do caso')
    with ro(database) as c:
        cutoff=c.execute('SELECT MAX(data) FROM movimento_item').fetchone()[0]
        raw={r['item']:r for r in rows(c,'''SELECT item,data,fator_fisico,fator_venda,fator_devolucao,fator_consignacao FROM movimento_item WHERE empresa=1 AND produto=17204''')}
        db_sizes={(r['item'],r['posicao']):r['efeito_fisico'] for r in rows(c,'''SELECT item,posicao,efeito_fisico FROM movimento_tamanho JOIN movimento_item USING(item) WHERE empresa=1 AND produto=17204''')}
    balances=defaultdict(lambda:[0]*5); consign=defaultdict(lambda:[0]*5)
    prev=[0]*5; checked=0; matched=0; missing=[]; soma=[0]*5; september=None
    for line,r in enumerate(ledger[2:],3):
        if not isinstance(r[0],datetime):continue
        operation=str(r[1]); q=float(r[8]); sizes=[float(v or 0) for v in r[23:28]]
        if any(float(v or 0)!=0 for v in r[28:37]):raise ValueError('Grade inesperada')
        cancelled=operation=='VENDAS' and r[5]==0 and r[6]==0
        factor=0 if cancelled or operation=='ACERTO CONSIGNADO' else 1 if q>0 else -1 if q<0 else 0
        cf=1 if operation=='REMESSA CONSIGNADA' else -1 if operation in ('DEVOLUCAO CONSIGNADO','ACERTO CONSIGNADO') else 0
        effects=[v*factor for v in sizes]
        current=[float(v or 0) for v in r[9:14]]
        if any(not math.isclose(cur-old,e,abs_tol=1e-6) for cur,old,e in zip(current,prev,effects)):
            raise ValueError(f'Grade nao concilia na linha {line}')
        if not math.isclose(sum(current),float(r[7]),abs_tol=1e-6):raise ValueError('Saldo total nao concilia')
        b=int(r[41]);seq=int(r[40]);day=r[0].date().isoformat()
        for j,e in enumerate(effects):balances[b][j]+=e;consign[b][j]+=sizes[j]*cf
        if seq in raw:
            if raw[seq]['fator_fisico']!=factor or raw[seq]['fator_consignacao']!=cf:raise ValueError(f'Regra SQL diverge do extrato: {seq}')
            for j,e in enumerate(effects,1):
                if not math.isclose(db_sizes.get((seq,j),0),e,abs_tol=1e-6):raise ValueError(f'Grade SQL diverge: {seq}')
            matched+=1
        else:missing.append({'item':seq,'linha':line,'data':day})
        if seq==538106:
            september={'linha':line,'data_entrada':day,'documento':r[2],'filial':b,'grade':dict(zip(['PP','P','M','G','GG'],sizes)),'integracao':r[49]}
            if (b,day,sizes,r[49])!=(6,'2026-09-03',[0,1,2,1,0],63032):raise ValueError('Entrada Sombrio nao corresponde ao relato')
        prev=current;checked+=1
    if september is None:raise ValueError('Entrada Sombrio ausente')
    if digest(workbook)!=before:raise ValueError('Planilha mudou durante a leitura')
    return {'fonte':str(workbook.resolve()),'sha256':before,'planilha_preservada':True,
      'movimentos_conferidos':checked,'itens_comparados_sqlite':matched,'itens_fora_sqlite':missing,
      'data_maxima_sqlite':cutoff,'ausentes_ate_data_maxima_sqlite':[r for r in missing if r['data']<=cutoff],
      'ultimo_dia_extrato':day,'entrada_sombrio':september,
      'estoque_registrado':[{'filial':b,'grade':dict(zip(['PP','P','M','G','GG'],balances[b])),'total':sum(balances[b]),'consignado':sum(consign[b])} for b in sorted(balances)],
      'total_registrado':sum(map(sum,balances.values())),
      'observacao':'Hipotese de G lancada sem envio nao altera saldo registrado. Entrada Sombrio ja estava no extrato. Nao comprova cancelamento do documento 1267.'}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--extrato',type=Path,default=ROOT/'movimentos_top_natalia.xlsx')
    p.add_argument('--estoque-db',type=Path,required=True)
    p.add_argument('--saida',type=Path,required=True)
    args=p.parse_args()
    if args.saida.exists():p.error('Saida ja existe; escolha outro nome para preservar o historico')
    result=audit(args.extrato,args.estoque_db);args.saida.parent.mkdir(parents=True,exist_ok=True)
    save(args.saida,result)
    print('Conferidos:',result['movimentos_conferidos'],'; saldo registrado:',result['total_registrado'])


if __name__=='__main__':main()
