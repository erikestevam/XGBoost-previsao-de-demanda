# Previsão de Demanda em Varejo de Moda Utilizando XGBoost

[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![XGBoost](https://img.shields.io/badge/model-XGBoost-orange.svg)](https://xgboost.readthedocs.io/)
[![Scikit-Learn](https://img.shields.io/badge/library-Scikit--Learn-yellow.svg)](https://scikit-learn.org/)
[![UFES](https://img.shields.io/badge/UFES-CCENS-red.svg)](https://ccens.ufes.br/)

Repositório de código-fonte da monografia de Conclusão de Curso (TCC) em **Sistemas de Informação** da **Universidade Federal do Espírito Santo (UFES)**.

* **Autor:** Erik Estevam Martins Rodrigues Oliveira
* **Orientador:** Prof. Dr. Jacson Rodrigues Correia da Silva
* **Instituição:** Universidade Federal do Espírito Santo (UFES)

---

## Visão Geral do Projeto

No varejo de moda, o ciclo de vida curto dos produtos, a volatilidade de preferências do consumidor e a forte sazonalidade impõem elevada incerteza ao planejamento da produção e à gestão de estoque. Sistemas corporativos de gestão integrada (ERP) frequentemente recorrem a heurísticas estáticas de médias móveis, gerando rupturas frequentes de estoque ou excessos que exigem liquidações agressivas.

Este trabalho propõe, implementa e avalia um pipeline computacional de previsão de demanda baseado no algoritmo **Extreme Gradient Boosting (XGBoost)**, comparado ao **Random Forest** e a métodos clássicos (Média Móvel e Naive). O modelo integra os dados transacionais de vendas e estoque do ERP a fontes externas abertas de **meteorologia diária de superfície (INMET)** e **indicadores macroeconômicos do comércio varejista (IBGE/PMC)**.

### Principais Resultados

* **96,37% de acurácia agregada** no teste cego (*walk-forward out-of-time*) para a categoria de Moda Praia (5.341 peças previstas versus 5.542 observadas, desvio relativo de apenas -3,63%), superando a Média Móvel (-37,48%) e o Random Forest (+18,72% de sobrestimação).
* **Erro Médio Absoluto (MAE)** no nível granular de modelo semanal situado entre **1,58 e 1,64 peças por semana**.
* **Diagnóstico Operacional no PCP:** Identificação antecipada de um déficit estrutural de corte de **1.603 peças** na próxima coleção de fitness frente às Ordens de Produção programadas, viabilizando o rebalanceamento fabril antes do pico sazonal.
* **Explicabilidade:** Análise de importância de atributos com **Tree SHAP**, evidenciando o papel de defasagens autorregressivas imediatas e a influência da temperatura máxima diária na modulação do consumo de moda praia.

---

## Arquitetura do Pipeline

```text
[ERP (Firebird)] ──► [Extração e Saneamento SQL]
                                         │
[INMET Clima (BDMEP)]         ──► [Camada Semântica & Views (SQLite)]
                                         │
[IBGE / SIDRA (PMC 8882)]     ──► [Engenharia de Atributos & Lags]
                                         │
                                  [Divisão Temporal Estrita]
                                  (Walk-Forward Out-of-Time)
                                         │
                           ┌─────────────┴─────────────┐
                           ▼                           ▼
                   [Modelo XGBoost]            [Random Forest]
                           │                           │
                           └─────────────┬─────────────┘
                                         ▼
                             [Avaliação & Métricas]
                             (MAE, RMSE, WMAPE, Viés)
                                         │
                             [Tree SHAP & Ablação]
                                         │
                           [Subsídios ao PCP / Fábrica]
```

---

## Estrutura do Repositório

```text
.
├── scripts/
│   ├── criar_views_sql_tcc.py            # Criação de visões analíticas relacionais em SQLite
│   ├── etl_fontes_externas.py            # Coleta e consolidação de dados INMET e IBGE/PMC
│   ├── build_local_db.py                 # Estruturação e indexação do banco analítico local
│   ├── build_xgboost_dataset.py          # Engenharia de atributos, lags temporais e janelas
│   ├── train_xgboost.py                  # Treinamento e ajuste dos modelos XGBoost
│   ├── treinar_comparacao_rf_xgboost.py  # Comparação sistemática entre XGBoost, RF e baselines
│   ├── treinar_demanda_colecoes.py       # Modelagem hierárquica por coleção e linha macro
│   ├── executar_estudo_completo_tcc.py   # Pipeline mestre: ablação, SHAP e geração de figuras
│   ├── auditar_inmet_filiais.py          # Geocodificação e mapeamento de estações INMET
│   ├── auditar_caso_natalia.py           # Rotina de auditoria física de estoque e saneamento
│   ├── analisar_temporada_fitness.py     # Análise e projeções da categoria Moda Fitness
│   ├── analisar_temporada_verao.py       # Validação empírica do teste cego de verão
│   └── ...                               # Demais scripts de apoio e validação
├── requirements.txt                      # Dependências do ecossistema Python
├── .gitignore                            # Filtro estrito para sigilo de dados corporativos
└── README.md                             # Documentação do projeto
```

---


### Execução dos Pipelines

1. **Construção das Visões Analíticas (SQLite):**
   ```bash
   python3 scripts/criar_views_sql_tcc.py
   ```

2. **Ingestão e Processamento das Fontes Externas (INMET e IBGE):**
   ```bash
   python3 scripts/etl_fontes_externas.py
   ```

3. **Treinamento e Comparação dos Modelos (XGBoost vs. Random Forest vs. Média Móvel):**
   ```bash
   python3 scripts/treinar_comparacao_rf_xgboost.py
   ```

4. **Estudo Completo (Ablação Sistemática e Explicabilidade SHAP):**
   ```bash
   python3 scripts/executar_estudo_completo_tcc.py
   ```

---

## Métricas de Avaliação

Os modelos foram comparados com base nas seguintes métricas formais:
* **MAE (Mean Absolute Error):** Desvio médio absoluto na unidade de peças físicas.
* **RMSE (Root Mean Squared Error):** Sensibilidade a erros e desvios extremos de previsão.
* **WMAPE (Weighted Mean Absolute Percentage Error):** Erro percentual ponderado pelo volume total, robusto a séries intermitentes com demanda nula.
* **Viés Percentual (Bias):** Identificação de tendências sistemáticas de subestimação (risco de ruptura) ou superestimação (risco de sobreestoque).




