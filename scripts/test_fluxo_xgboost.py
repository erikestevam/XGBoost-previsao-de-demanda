"""Verificacoes locais rapidas, sem alterar o banco real ou treinar modelos."""
import sqlite3
import unittest
from datetime import date
import pandas as pd
from build_xgboost_dataset import collection_rule, create_xgboost_views
from train_xgboost import load_split, prepare_features, CATEGORICAL_FEATURES, NUMERIC_FEATURES


class FluxoTests(unittest.TestCase):
    def test_collection_boundaries(self):
        for name in ('FITNESS 2023', 'BASICO FITNESS 25', 'VERÃO 24/25', 'VERAO 22-23'):
            self.assertIsNotNone(collection_rule(name), name)
        for name in ('FITNESS 2022', 'VERAO 2021-2022', 'LINGERIE', 'PIJAMA 2024'):
            self.assertIsNone(collection_rule(name), name)

    def test_windows_keep_stores_separate(self):
        c = sqlite3.connect(':memory:')
        cols = 'periodo TEXT,variante_sk INTEGER,produto_sk INTEGER,filial_sk INTEGER,modelo_codigo INTEGER,grupo_codigo INTEGER,colecao_codigo INTEGER,cor_codigo INTEGER,tamanho_posicao INTEGER,demanda_liquida REAL,quantidade_devolvida REAL,preco_medio REAL,estoque_final REAL,dias_sem_estoque REAL,teve_ruptura REAL,idade_produto_periodos INTEGER'
        c.execute('CREATE TABLE base (' + cols + ')')
        c.execute('CREATE VIEW vw_ml_base AS SELECT * FROM base')
        c.execute('CREATE TABLE dim_tempo(fim_semana TEXT,feriado INTEGER)')
        for store, amounts in ((2, (1, 2, 3)), (3, (100, 200, 300))):
            for period, amount in zip(('2025-12-21', '2025-12-28', '2026-01-04'), amounts):
                c.execute('INSERT INTO base VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', (period,1,1,store,1,1,1,1,1,amount,0,10,None,None,None,1))
        create_xgboost_views(c, date(2025,12,31), date(2026,4,30))
        rows = c.execute("SELECT filial_sk,demanda_lag_1,target_demanda_h1,conjunto FROM vw_xgb_dataset_h1 WHERE target_periodo='2026-01-04' ORDER BY filial_sk").fetchall()
        self.assertEqual(rows, [(2,2,3,'VALIDACAO'), (3,200,300,'VALIDACAO')])
        frame = load_split(c, pd, 'treino')
        self.assertTrue(frame.columns.is_unique)
        self.assertEqual(list(frame.columns).count('filial_sk'), 1)
        c.close()

    def test_categories_learned_only_from_train(self):
        data = {k: [1] for k in CATEGORICAL_FEATURES + NUMERIC_FEATURES}
        train = pd.DataFrame(data)
        test = pd.DataFrame(data)
        test['modelo_codigo'] = 999
        x, names = prepare_features(pd, {'treino': train, 'teste': test})
        self.assertTrue(pd.isna(x['teste']['modelo_codigo'].iloc[0]))
        self.assertEqual(len(names), len(set(names)))


if __name__ == '__main__':
    unittest.main()
