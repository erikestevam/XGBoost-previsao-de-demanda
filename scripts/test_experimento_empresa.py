"""Testes sinteticos sem banco empresarial nem treinamento longo."""
import sqlite3
import unittest
from datetime import date
import pandas as pd
from experimento_empresa import aggregate, encode, NUMERIC, plan_quantity


class EmpresaTests(unittest.TestCase):
    def test_aggregate_calendar_and_lags(self):
        c=sqlite3.connect(':memory:')
        c.executescript('''
        CREATE TABLE dim_produto(produto_sk,empresa_codigo,produto_codigo,produto_nome,modelo_codigo,colecao_codigo,colecao_nome,grupo_codigo);
        INSERT INTO dim_produto VALUES(1,1,10,'P preto',7,23,'FITNESS 2023',1),(2,1,11,'P azul',7,23,'FITNESS 2023',1),
          (3,1,12,'P outra colecao',7,24,'FITNESS 2024',1),(4,1,13,'Sem modelo',NULL,23,'FITNESS 2023',1);
        CREATE TABLE cfg_colecao_modelo(colecao_nome,ativa);
        INSERT INTO cfg_colecao_modelo VALUES('FITNESS 2023',1),('FITNESS 2024',1);
        CREATE TABLE dim_filial(filial_sk,filial_codigo);
        INSERT INTO dim_filial VALUES(2,2),(3,3),(1,1);
        CREATE TABLE dim_tempo(tempo_sk,fim_semana);
        INSERT INTO dim_tempo VALUES(1,'2025-12-21'),(2,'2025-12-28'),(3,'2026-01-04');
        CREATE TABLE fato_demanda_periodo(periodo);
        INSERT INTO fato_demanda_periodo VALUES('2026-01-04');
        CREATE TABLE fato_venda_item(produto_sk,tempo_sk,filial_sk,quantidade_vendida,quantidade_devolvida,valor_bruto);
        INSERT INTO fato_venda_item VALUES(1,1,2,2,0,20),(2,1,3,3,0,30),
          (1,1,1,999,0,9990),(3,1,2,11,0,110),(4,3,2,8,0,80),(1,3,2,100,2,1000);
        ''')
        aggregate(c)
        self.assertEqual(c.execute("SELECT vendas FROM emp_semanas WHERE grupo_id='M:1:7:23' ORDER BY periodo").fetchall(),[(5,),(0,),(100,)])
        row=c.execute("SELECT lag_1,media_4,alvo,conjunto FROM vw_emp_dataset WHERE grupo_id='M:1:7:23' AND target_periodo='2026-01-04'").fetchone()
        self.assertEqual(row,(0,2.5,100,'validacao'))
        self.assertEqual(c.execute("SELECT COUNT(*) FROM emp_semanas WHERE grupo_id='P:1:13:23'").fetchone()[0],1)
        self.assertEqual(c.execute('SELECT COUNT(*) FROM vw_emp_previsao').fetchone()[0],3)
        c.close()

    def test_unknown_categories_are_missing(self):
        base={n:[1.] for n in NUMERIC}
        train=pd.DataFrame(dict(base,grupo_id=['a'],mes=[1],semana=[1]))
        test=train.copy();test['grupo_id']='b'
        x,v=encode(pd,{'treino':train,'teste':test})
        self.assertTrue(pd.isna(x['teste'].grupo_id.iloc[0]))
        self.assertEqual(v['grupo_id'],['a'])

    def test_planning_blocks_stale_missing_and_wrong_horizon(self):
        b=dict(data_referencia='2026-09-06',horizonte_dias=7,estoque_utilizavel=10,producao_programada=5,estoque_seguranca=2)
        self.assertEqual(plan_quantity(20.2,b,'2026-09-06','2026-09-13',date(2026,9,9))[0],8)
        self.assertIsNone(plan_quantity(20,b,'2026-08-23','2026-08-30',date(2026,9,9))[0])
        self.assertIsNone(plan_quantity(20,None,'2026-09-06','2026-09-13',date(2026,9,9))[0])
        b['horizonte_dias']=14
        self.assertIsNone(plan_quantity(20,b,'2026-09-06','2026-09-13',date(2026,9,9))[0])


if __name__=='__main__':unittest.main()
