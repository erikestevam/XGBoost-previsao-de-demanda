import sqlite3
import unittest
from avancar_estoque_demanda import classify, reconcile_transfers, reconstruct
from treinar_empresa_estoque import create_features, readiness


class EstoqueTests(unittest.TestCase):
    def test_venda_acerto_e_cancelamento(self):
        self.assertEqual(classify(5,5,'V','S','N')[1:5],(0,1,0,-1))
        self.assertEqual(classify(5,5,'S','S','P')[1:5],(-1,1,0,0))
        self.assertEqual(classify(5,22,'C','D','P')[1:5],(0,0,0,0))
        self.assertEqual(classify(5,12,'E','C','P')[1:5],(0,0,0,0))

    def test_matriz_nao_demanda_e_status_desconhecido(self):
        self.assertEqual(classify(1,11,'S','S','P')[1:5],(-1,0,0,0))
        self.assertIsNone(classify(5,5,'V','S','P')[1])
        self.assertIsNone(classify(5,99,'S','S','P')[1])
        self.assertEqual(classify(5,21,'R','R','P')[1:5],(-1,0,0,1))
        self.assertEqual(classify(5,22,'D','D','P')[1:5],(1,0,0,-1))

    def test_transferencia_exige_vinculo_e_grade(self):
        c=sqlite3.connect(':memory:')
        c.executescript('''CREATE TABLE movimento_item(item,movimento,empresa,produto,filial,filial_contraparte,data,integracao,classe,fator_fisico);
          CREATE TABLE movimento_tamanho(item,posicao,quantidade);
          CREATE TABLE transferencia(mov_saida,mov_entrada,empresa,produto,posicao,origem,destino,data_saida,data_entrada,saida,entrada,diferenca,status);''')
        c.executemany('INSERT INTO movimento_item VALUES (?,?,?,?,?,?,?,?,?,?)',[
          (1,100,1,9,1,6,'2026-08-21',None,'TRANSFERENCIA_SAIDA',-1),
          (2,200,1,9,6,1,'2026-09-03',100,'TRANSFERENCIA_ENTRADA',1),
          (3,300,1,9,1,5,'2026-09-02',None,'TRANSFERENCIA_SAIDA',-1)])
        c.executemany('INSERT INTO movimento_tamanho VALUES (?,?,?)',[(1,2,1),(1,3,2),(1,4,1),(2,2,1),(2,3,2),(2,4,1),(3,4,1)])
        reconcile_transfers(c)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM transferencia WHERE status='CONCILIADA'").fetchone()[0],3)
        self.assertEqual(c.execute('SELECT status FROM transferencia WHERE mov_saida=300').fetchone()[0],'SEM_ENTRADA_VINCULADA')

    def stock_db(self):
        c=sqlite3.connect(':memory:')
        c.executescript('''CREATE TABLE variante(empresa,produto,posicao);
          INSERT INTO variante VALUES (1,9,2);
          CREATE TABLE produto_escopo(empresa,produto,grupo_id);
          INSERT INTO produto_escopo VALUES (1,9,'M:1:9:1');
          CREATE TABLE movimento_item(empresa,produto,filial,local,data,anomalia,fator_fisico);
          CREATE TABLE vw_efeitos_diarios(empresa,produto,filial,local,posicao,data,variacao);
          INSERT INTO vw_efeitos_diarios VALUES (1,9,2,1,2,'2026-01-02',-1);
          CREATE TABLE estoque_dia(empresa,produto,filial,local,posicao,data,estoque,conhecido_em,evidencia,
            PRIMARY KEY(empresa,produto,filial,local,posicao,data));''')
        return c

    def anchor(self):
        return dict(empresa=1,produto=9,filial=2,local=1,posicao=2,data='2026-01-01',saldo=2,
          cobertura_ate='2026-01-03',conhecido_em='2026-01-02',evidencia='teste',validado=True,
          movimentos_completos=True,todos_locais_incluidos=True)

    def test_sem_ancora_nao_inventa_zero(self):
        c=self.stock_db();reconstruct(c,[],'2026-01-03')
        self.assertEqual(c.execute('SELECT COUNT(*) FROM estoque_dia').fetchone()[0],0)

    def test_ancora_fechamento_nao_usa_futuro_nem_cobertura_parcial(self):
        c=self.stock_db();reconstruct(c,[self.anchor()],'2026-01-03')
        self.assertEqual(c.execute('SELECT estoque FROM estoque_dia ORDER BY data').fetchall(),[(2,),(1,),(1,)])
        self.assertEqual(c.execute('SELECT conhecido_em FROM estoque_dia ORDER BY data LIMIT 1').fetchone()[0],'2026-01-02')
        self.assertIsNone(c.execute('SELECT estoque_completo FROM vw_estoque_modelo_dia LIMIT 1').fetchone()[0])

    def test_saldo_negativo_bloqueia_intervalo(self):
        c=self.stock_db();a=self.anchor();a['saldo']=0
        self.assertEqual(reconstruct(c,[a],'2026-01-03')[0]['status'],'BLOQUEADO_SALDO_NEGATIVO')
        self.assertEqual(c.execute('SELECT COUNT(*) FROM estoque_dia').fetchone()[0],0)

    def test_movimento_desconhecido_bloqueia(self):
        c=self.stock_db();c.execute("INSERT INTO movimento_item VALUES (1,9,2,1,'2026-01-02','',NULL)")
        self.assertEqual(reconstruct(c,[self.anchor()],'2026-01-03')[0]['status'],'BLOQUEADO_MOVIMENTO_NAO_CLASSIFICADO')

    def test_features_nao_leem_futuro(self):
        c=sqlite3.connect(':memory:')
        c.executescript('''CREATE TABLE base(grupo_id TEXT,origem TEXT,target_periodo TEXT,alvo REAL);
          INSERT INTO base VALUES ('g','2026-01-04','2026-01-11',1),('g','2026-01-11','2026-01-18',2);
          CREATE TABLE estoque_modelo(grupo_id TEXT,data TEXT,estoque_completo REAL,lojas_com_estoque INTEGER,conhecido_em TEXT);
          INSERT INTO estoque_modelo VALUES ('g','2026-01-04',10,5,'2026-01-05'),('g','2026-01-11',20,5,'2026-01-11'),('g','2026-01-18',999,5,'2026-01-18');''')
        create_features(c,'2026-01-18','2026-02-01')
        self.assertEqual(c.execute('SELECT estoque_fim_origem FROM features ORDER BY origem').fetchall(),[(None,),(20,)])
        self.assertIsNone(c.execute('SELECT estoque_medio_7d FROM features LIMIT 1').fetchone()[0])
        self.assertIn('SEM_PERIODO_TESTE',readiness(c,1)['bloqueios'])


if __name__=='__main__':unittest.main()
