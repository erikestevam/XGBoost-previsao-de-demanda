"""Corpus consolidado, sem registros privados; nao apaga exportacoes antigas."""
import json
import re
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT/'graphify-corpus-atual-20261005'
OUT = ROOT/'graphify-out'
RUN_DATE = '20261010'


def run():
    import graphify
    from graphify.detect import detect, detect_incremental
    from graphify.cache import check_semantic_cache
    CORPUS.mkdir(exist_ok=True)
    manifest = {}

    def copy(source, dest=None):
        source = ROOT/source
        if not source.exists():
            return
        rel = source.relative_to(ROOT)
        name = dest or str(rel).replace('\\','__').replace('/','__')
        shutil.copy2(source, CORPUS/name)
        manifest[name] = dict(source=str(rel).replace('\\','/'), representation='copia_documental_ou_codigo')

    for p in sorted(ROOT.glob('*.md')):
        copy(p.relative_to(ROOT))
    for p in sorted((ROOT/'scripts').glob('*.py')):
        copy(p.relative_to(ROOT))
    for p in sorted(ROOT.glob('*.ps1')):
        copy(p.relative_to(ROOT))
    for source in ['database/README.md','database/schema_analytics.sql',
        'database/validacao_estoque.json','metadata/analise-ddl/RELATORIO_DDL_CONFIRMADO.md',
        'metadata/analise-ddl/RELATORIO_FINAL_METADATA.md',
        'graphify-etapa1-corpus/Trabalho 01-Arquitetura de BI.md',
        'output/research/report-source.md','outputs/opitativa_bd_moderno/outline.md',
        'outputs/opitativa_bd_moderno/speech.md',
        'outputs/opitativa_bd_operacional/README.md',
        'outputs/opitativa_bd_operacional/outline.md',
        'outputs/opitativa_bd_operacional/speech.md',
        'output/auditoria_inmet_filiais/20261010/RELATORIO.md',
        'output/demanda_colecoes/20261005_base24_09/execucao.json',
        'output/demanda_colecoes/20261005_base24_09/verificacao.json',
        'output/demanda_colecoes/20261005_base24_09/metricas.json',
        'output/ancoras/20260918_090804_515577/RELATORIO.md',
        'output/estoque/20260918_090335_504166/RELATORIO.md']:
        copy(Path(source))
    for folder in ['output/lancamento_maio_tassia','output/empresa_estoque','output/empresa']:
        dirs = sorted(p for p in (ROOT/folder).glob('*') if p.is_dir())
        if dirs:
            for pattern in ['RELATORIO.md','resumo.json','prontidao.json','metricas.json']:
                copy((dirs[-1]/pattern).relative_to(ROOT))

    # Uma fonte por tabela. Conteudo nao e copiado; estruturas e proveniencia somente.
    chosen, replaced = {}, []
    for folder in ['Dados24-09','dados15-09','Dados27-08']:
        for p in sorted((ROOT/folder).glob('*.sql')):
            if p.name.upper() in chosen:
                replaced.append(dict(older=str(p.relative_to(ROOT)), preferred=chosen[p.name.upper()]['source']))
                continue
            with p.open(encoding='utf8',errors='replace') as f:
                first = f.readline()
            match = re.search(r'INSERT\s+INTO\s+(\w+)\s*\(([^)]+)\)',first,re.I)
            chosen[p.name.upper()] = dict(table=p.stem, source=str(p.relative_to(ROOT)).replace('\\','/'),
                bytes=p.stat().st_size, columns=[c.strip() for c in match.group(2).split(',')] if match else [],
                older_complement=folder!='Dados24-09', empty=p.stat().st_size==0)
    schema_lines = ['# Estruturas SQL e precedência de versões',
        'Somente colunas e caminhos. Nenhum registro transacional foi copiado.',
        'Prioridade por tabela: Dados24-09 > dados15-09 > Dados27-08.',
        'Fonte anterior permanece apenas se a tabela não existe na pasta posterior.',
        'Arquivo vazio não confirma exclusão nem fechamento. Data da pasta não prova fechamento contábil.', '']
    for rec in chosen.values():
        schema_lines += [f"## {rec['table']}",f"Fonte: `{rec['source']}`; bytes={rec['bytes']}; complementar antiga={rec['older_complement']}; vazio={rec['empty']}.",
                         'Colunas: '+(', '.join(rec['columns']) or 'estrutura não extraída; arquivo vazio ou formato diferente'), '']
    (CORPUS/'ESTRUTURAS_SQL_ATUAIS.md').write_text('\n'.join(schema_lines),encoding='utf8')
    manifest['ESTRUTURAS_SQL_ATUAIS.md']=dict(source='SQL: versao mais recente de cada tabela',representation='somente_estrutura_e_proveniencia')
    csv_lines=['# Inventário complementar CSV','Datas dos CSV não comprovadas; não substituem SQL mais recente. Somente cabeçalhos, sem registros.','']
    for p in sorted((ROOT/'csv').glob('*.csv')):
        with p.open(encoding='utf-8-sig',errors='replace') as f:
            header=f.readline().strip()
        csv_lines += [f"## {p.stem}", f"Fonte: `csv/{p.name}`; bytes={p.stat().st_size}.", 'Cabeçalho: '+header[:4000], '']
    (CORPUS/'INVENTARIO_CSV_COMPLEMENTAR.md').write_text('\n'.join(csv_lines),encoding='utf8')
    manifest['INVENTARIO_CSV_COMPLEMENTAR.md']=dict(source='csv/',representation='somente_cabecalhos')
    provenance=dict(selected_sql=list(chosen.values()), superseded_sql=replaced, sources=manifest,
                    policy='Arquivos originais preservados. Apenas fontes preferenciais no corpus; sem valores privados.')
    (OUT/f'fontes_atualizacao_{RUN_DATE}.json').write_text(json.dumps(provenance,ensure_ascii=False,indent=2),encoding='utf8')
    backup=OUT/'historico'/datetime.now().strftime('%Y%m%d_%H%M%S')
    backup.mkdir(parents=True)
    for name in ['graph.json','graph.html','GRAPH_REPORT.md','manifest.json','cost.json']:
        if (OUT/name).exists():shutil.copy2(OUT/name,backup/name)
    (OUT/'.graphify_python').write_text(__import__('sys').executable,encoding='utf8')
    detection=detect(CORPUS)
    (OUT/'.graphify_detect.json').write_text(json.dumps(detection,ensure_ascii=False,indent=2),encoding='utf8')
    inc=detect_incremental(CORPUS,manifest_path=str(OUT/'manifest_consolidado.json'))
    (OUT/'.graphify_incremental.json').write_text(json.dumps(inc,ensure_ascii=False,indent=2),encoding='utf8')
    code=detection['files'].get('code',[])
    semantic=[f for k,fs in detection['files'].items() if k!='code' for f in fs]
    nodes,edges,hypers,uncached=check_semantic_cache(semantic)
    (OUT/'.graphify_cached.json').write_text(json.dumps(dict(nodes=nodes,edges=edges,hyperedges=hypers),ensure_ascii=False,indent=2),encoding='utf8')
    (OUT/'.graphify_uncached.json').write_text(json.dumps(uncached,ensure_ascii=False,indent=2),encoding='utf8')
    print('Corpus:',detection['total_files'],'arquivos;',detection['total_words'],'palavras')
    print('Categorias:',{k:len(v) for k,v in detection['files'].items()})
    print('Sensíveis ignorados:',len(detection.get('skipped_sensitive',[])))
    print('SQL preferenciais:',len(chosen),'versões antigas retiradas do corpus:',len(replaced))
    print('Complementos antigos:',[r['source'] for r in chosen.values() if r['older_complement']])
    print('Cache semantico:',len(semantic)-len(uncached),'hits;',len(uncached),'a extrair')
    print('Incremental:',inc.get('new_total'),'arquivos novos/alterados')
    print('Backup:',backup)
    if detection['total_files']>200 or detection['total_words']>2000000:
        raise SystemExit('Corpus consolidado ainda supera limite; confirmar recorte antes de extrair.')


if __name__=='__main__':run()
