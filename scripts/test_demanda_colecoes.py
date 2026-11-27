"""Invariantes de corte, agregacao, categorias e ausencia de vazamento."""
import unittest
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
import numpy as np
import pandas as pd
from treinar_demanda_colecoes import features, prepare_series, encode, FEATURES, collection_rule, read_events


class DemandTests(unittest.TestCase):
    def events(self):
        return pd.DataFrame(dict(serie=['A']*16+['B']*16,colecao=['VERAO 25/26']*32,
            linha=['VERAO']*32,ano_colecao=[2025]*32,
            periodo=list(pd.date_range('2026-01-04',periods=16,freq='W-SUN'))*2,
            vendas=list(range(16))*2,devolucoes=[0]*32))

    def test_horizon_lags_are_origin_only(self):
        base=prepare_series(self.events(),'modelo',pd.Timestamp('2026-04-19'))
        for h in range(1,5):
            f=features(base,h)
            a=f[f.serie=='A'].reset_index(drop=True)
            self.assertEqual(a.loc[8,'lag_1'],8)
            self.assertEqual(a.loc[8,'lag_2'],7)
            self.assertEqual(a.loc[8,'media_4'],6.5)
            self.assertEqual(a.loc[8,'alvo'],8+h)
            self.assertEqual((a.loc[8,'data_alvo']-a.loc[8,'periodo']).days,7*h)
        modified=base.copy()
        modified.loc[modified.periodo>pd.Timestamp('2026-03-01'),'vendas']=9999
        before=features(base,4); after=features(modified,4)
        mask=before.periodo<=pd.Timestamp('2026-03-01')
        pd.testing.assert_frame_equal(before.loc[mask,FEATURES],after.loc[mask,FEATURES])

    def test_totals_and_dense_zero(self):
        e=self.events().drop(index=[1,17])
        totals=[]
        for level in ['modelo','colecao','linha']:
            s=prepare_series(e,level,pd.Timestamp('2026-04-26'))
            totals.append(s.vendas.sum())
            self.assertTrue((s[s.periodo==pd.Timestamp('2026-04-26')].vendas==0).all())
        self.assertEqual(totals,[e.vendas.sum()]*3)

    def test_categories_and_no_finance(self):
        self.assertEqual(collection_rule('FITNESS VERAO 25/26'),('FITNESS',2025))
        self.assertEqual(collection_rule('VERÃO 24/25'),('VERAO',2024))
        self.assertIsNone(collection_rule('FITNESS 2022'))
        self.assertIsNone(collection_rule('PRIMAVERA/VERAO'))
        self.assertFalse(any(x in ' '.join(FEATURES) for x in ['preco','receita','custo','desconto']))
        f=features(prepare_series(self.events(),'modelo',pd.Timestamp('2026-04-19')),1)
        encoded=encode(f,{'serie':['A'],'linha':['VERAO']})
        self.assertTrue(encoded.loc[f.serie=='B','serie'].isna().all())

    def test_sql_scope_and_quantity(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp); db=path/'base.db'
            with closing(sqlite3.connect(db)) as c:
                c.executescript('''CREATE TABLE raw_colecao(CLO_COD,CLO_NOM);
                    INSERT INTO raw_colecao VALUES (71,'VERAO 25/26'),(72,'FITNESS VERAO 25/26');
                    CREATE TABLE raw_produto(PRO_COD,PRO_EMP,PRO_CLO,PRO_MDL,PRO_NOM);
                    INSERT INTO raw_produto VALUES (90001,1,71,1,'Vestido'),(90002,1,NULL,2,'Top'),(90003,1,NULL,3,'Indefinido');
                    CREATE TABLE raw_modelo(MDL_EMP,MDL_COD,MDL_CLO,MDL_NOM);
                    INSERT INTO raw_modelo VALUES (1,1,71,'Vestido'),(1,2,72,'Top'),(1,3,NULL,'Indefinido');
                    CREATE TABLE raw_movimento(MOV_COD,MOV_DTE,MOV_FIL,MOV_EMP,MOV_OPC,MOV_SIT);''')
                cols=['MOI_EMP','MOI_PRO','MOI_MOV','MOI_FIL','MOI_GRD','MOI_QTD']+[f'MOI_Q{i:02d}' for i in range(1,15)]
                c.execute('CREATE TABLE raw_movimentoitens('+','.join(cols)+')')
                cases=[(2,5,'A',1,90001,3,-1,999), # graded qty =4, not999
                       (2,12,'A',1,90001,0,0,2), # return fallback
                       (1,5,'A',1,90001,8,0,8), # factory
                       (2,10,'A',1,90001,8,0,8), # transfer
                       (2,5,'C',1,90001,8,0,8), # cancelled
                       (2,5,'A',None,90001,8,0,8), # material
                       (3,5,'A',1,90002,5,0,5), # model category fallback
                       (2,5,'A',1,90003,3,0,3)] # unresolved
                for i,(fil,op,status,grade,prod,q1,q2,qtd) in enumerate(cases,1):
                    c.execute('INSERT INTO raw_movimento VALUES(?,?,?,?,?,?)',(i,'2026-09-13',fil,1,op,status))
                    row=[1,prod,i,fil,grade,qtd,q1,q2]+[0]*12
                    c.execute('INSERT INTO raw_movimentoitens VALUES('+','.join(['?']*20)+')',row)
                c.commit()
            events,cut,audit=read_events(db,path,pd.Timestamp('2026-09-24'))
            self.assertEqual(events.vendas.sum(),9)
            self.assertEqual(events.devolucoes.sum(),2)
            self.assertEqual(audit['categorias_recuperadas_modelo'],1)
            self.assertEqual(audit['quantidade_nao_categorizada'],3)
            self.assertEqual(cut,pd.Timestamp('2026-09-13'))


if __name__=='__main__':
    unittest.main()
