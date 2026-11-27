"""Empacota modelos e auditorias, sem banco privado nem dados financeiros."""
import argparse
import json
from pathlib import Path
import zipfile
import pandas as pd

ROOT=Path(__file__).resolve().parents[1]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pacote',type=Path)
    args=parser.parse_args()
    directory=args.pacote.resolve()
    verification=json.loads((directory/'verificacao.json').read_text(encoding='utf-8'))
    required={'metricas_recalculadas','selecao_somente_validacao','sem_features_financeiras'}
    if verification['status']!='VERIFICADO' or not required.issubset(set(verification['testes'])):
        raise ValueError('Execute a verificacao completa antes de empacotar')
    forecasts=pd.read_csv(directory/'previsoes.csv')
    for level in ['colecao','linha']:
        forecasts[forecasts.nivel==level].to_csv(directory/f'previsoes_{level}.csv',index=False,encoding='utf-8-sig')
    archive=directory.parent/(directory.name+'.zip')
    with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as z:
        for f in sorted(directory.iterdir()):
            if f.is_file() and f.suffix in {'.json','.csv'}:
                z.write(f,Path('resultados')/f.name)
        for name in ['PASSO_A_PASSO_COLECOES.md','RESULTADO_MODELO_COLECOES.md','requirements-colecoes.txt','EXECUTAR_COLECOES.ps1']:
            z.write(ROOT/name,name)
        for name in ['treinar_demanda_colecoes.py','test_demanda_colecoes.py','verificar_pacote_colecoes.py','build_xgboost_dataset.py','build_local_db.py']:
            z.write(ROOT/'scripts'/name,Path('scripts')/name)
    with zipfile.ZipFile(archive) as z:
        assert z.testzip() is None
        assert not any(Path(n).suffix in {'.db','.sqlite','.sql'} for n in z.namelist())
    print(archive)


if __name__=='__main__':
    main()
