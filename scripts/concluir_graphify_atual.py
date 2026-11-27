"""Publica o novo grafo consolidado, com backup e verificacoes de proveniencia."""
import argparse
import copy
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'graphify-out'
CORPUS=ROOT/'graphify-corpus-atual-20261005'
RUN_DATE='20261010'


def read(name):return json.loads((OUT/name).read_text(encoding='utf8'))
def write(name,data):(OUT/name).write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf8')


def load_graph():
    from graphify.build import build_from_json
    return build_from_json(read('.graphify_extract_atual.json'))


def build():
    from graphify.build import build_from_json
    from graphify.cluster import cluster, score_all
    from graphify.analyze import god_nodes, surprising_connections, graph_diff
    from graphify.cache import save_semantic_cache
    from networkx.readwrite import json_graph
    a=read('.graphify_ast_atual.json')
    cached_semantic=read('.graphify_cached.json')
    fresh=read('.graphify_chunk_10.json')
    s={key:cached_semantic.get(key,[])+fresh.get(key,[]) for key in ['nodes','edges','hyperedges']}
    assert s['nodes'] and s['edges'], 'Extracao semantica ausente/vazia'
    provenance=read(f'fontes_atualizacao_{RUN_DATE}.json')['sources']
    inverse={v['source']:k for k,v in provenance.items()}

    def original(path):
        value=str(path).replace('\\','/')
        base=Path(value).name
        if base in provenance:
            info=provenance[base]
            if info['representation']!='copia_documental_ou_codigo':
                return 'graphify-corpus-atual-20261005/'+base
            return info['source']
        return value

    cached=copy.deepcopy(s)
    for entries in [cached['nodes'],cached['edges'],cached.get('hyperedges',[])]:
        for item in entries:
            orig=original(item.get('source_file',''))
            if orig in inverse:item['source_file']=str(CORPUS/inverse[orig])
    save_semantic_cache(cached['nodes'],cached['edges'],cached.get('hyperedges',[]),
                        root=ROOT,allowed_source_files=list(CORPUS.glob('*.md')))
    nodes={}
    edges=[]
    for data in [a,s]:
        for n in data['nodes']:
            n=copy.deepcopy(n)
            n['source_file']=original(n.get('source_file',''))
            nodes[n['id']]=dict(nodes.get(n['id'],{}),**n)
        for e in data['edges']:
            e=copy.deepcopy(e)
            e['source_file']=original(e.get('source_file',''))
            e.setdefault('confidence','EXTRACTED')
            if e['confidence']=='EXTRACTED':e['confidence_score']=1.0
            assert isinstance(e.get('confidence_score'),(int,float)), f'Confianca ausente: {e}'
            edges.append(e)
    unresolved=[]
    complete=[]
    for e in edges:
        if e['source'] in nodes and e['target'] not in nodes and e.get('relation') in ['imports','imports_from','re_exports']:
            nodes[e['target']]=dict(id=e['target'],label=e['target'],file_type='code',
                                    external=True,source_file='',source_location=None)
        if e['source'] not in nodes or e['target'] not in nodes:
            unresolved.append(e)
        else:complete.append(e)
    write(f'referencias_nao_resolvidas_{RUN_DATE}.json',unresolved)
    edges=complete
    seen=set()
    unique=[]
    for e in edges:
        assert e['source'] in nodes and e['target'] in nodes, f'Edge orfa: {e}'
        key=(e['source'],e['target'],e.get('relation'),e.get('source_file'),e.get('source_location'))
        if key not in seen:unique.append(e);seen.add(key)
    hypers=copy.deepcopy(s.get('hyperedges',[]))
    for h in hypers:
        h['source_file']=original(h.get('source_file',''))
        assert all(n in nodes for n in h['nodes'])
    payload=dict(nodes=list(nodes.values()),edges=unique,hyperedges=hypers,
                 input_tokens=0,output_tokens=0,
                 token_usage_status='UNAVAILABLE: collaboration tool did not expose real token usage')
    write('.graphify_extract_atual.json',payload)
    G=build_from_json(payload)
    assert G.number_of_nodes()>0
    communities=cluster(G)
    cohesion=score_all(G,communities)
    gods=god_nodes(G,top_n=3)
    surprises=surprising_connections(G,communities,top_n=2)
    labels={cid:'Community '+str(cid) for cid in communities}
    analysis=dict(communities={str(k):v for k,v in communities.items()},cohesion=cohesion,
                  gods=gods,surprises=surprises,labels=labels)
    write('.graphify_analysis_atual.json',analysis)
    old=json_graph.node_link_graph(read('graph.json'),edges='links')
    diff=graph_diff(old,G)
    write(f'diferencas_atualizacao_{RUN_DATE}.json',diff)
    print(diff['summary'])
    print('GRAFO',G.number_of_nodes(),'nos;',G.number_of_edges(),'arestas;',len(communities),'comunidades')
    for cid, members in communities.items():
        ranked=sorted(members,key=lambda n:-G.degree(n))
        print('COMUNIDADE',cid,'n=',len(members),'cohesion=',round(cohesion[cid],4),
              '|','; '.join(G.nodes[n].get('label',n) for n in ranked[:8]))
    if a.get('failed_sources'):print('FONTES AST NAO SUPORTADAS/COM FALHA',a['failed_sources'])


def finalize():
    from graphify.analyze import suggest_questions
    from graphify.report import generate
    from graphify.export import to_json,to_html
    from graphify.detect import save_manifest
    from graphify.benchmark import run_benchmark,print_benchmark
    from networkx.readwrite import json_graph
    G=load_graph()
    analysis=read('.graphify_analysis_atual.json')
    communities={int(k):v for k,v in analysis['communities'].items()}
    cohesion={int(k):v for k,v in analysis['cohesion'].items()}
    labels={int(k):v for k,v in read('.graphify_labels_atual.json').items()}
    questions=suggest_questions(G,communities,labels)[:2]
    detection=read('.graphify_detect.json')
    # Zero e placeholder da API, substituido explicitamente no relatorio.
    report=generate(G,communities,cohesion,labels,analysis['gods'],analysis['surprises'],
                    detection,dict(input=0,output=0),str(CORPUS),suggested_questions=questions)
    report=report.replace('- Token cost: 0 input · 0 output',
        '- Token cost: não disponibilizado pelas ferramentas; zeros da extração são placeholders, não medição.')
    policy=f'''\n## Atualização e precedência (10/10/2026)\n\n- Recorte consolidado aprovado pelo usuário: {detection['total_files']} arquivos; sem registros transacionais brutos.\n- 418 fontes SQL preferenciais; 347 versões anteriores retiradas da representação, não apagadas.\n- Prioridade por tabela: Dados24-09 > dados15-09 > Dados27-08; complementos antigos mantêm sua proveniência.\n- Extração AST refeita; 21 documentos semânticos reaproveitados e seis novos/alterados extraídos por agente. Versão anterior salva em `historico/`.\n- BI operacional descritivo e TCC preditivo são escopos distintos. Slides não implementam fatos, views ou painéis propostos.\n- Contagens de cadastro, produção e calendário denso da atualização documental correspondem ao corte de 15/09, não ao experimento de 24/09.\n- SIDRA, DTB e INMET recebidos e inspecionados; integração externa ainda proposta, não executada.\n- Estoque: 20 âncoras Natalia validadas e 384 registros diários parciais; não histórico completo da empresa.\n- Documentos de experimentos anteriores são históricos, não autorização de produção.\n- Relações inferidas expressam interpretação documental, não validação dos dados nem dependência executada.\n- Esta rodada não altera SQLite, saldos, exportações do ERP ou modelos de previsão.\n'''
    policy=policy.replace('21 documentos semânticos reaproveitados e seis novos/alterados extraídos por agente',
                          'cache semântico reaproveitado e documentos novos/alterados extraídos por agente')
    policy+='\n- Última confirmação geográfica: filial 5 São José do Rio Preto/SP; filial 6 Sombrio/SC. A inversão intermediária foi revogada.\n- Auditoria meteorológica local executada: 2.435 arquivos, 654 estações e 88 pares estação/ano. Associações ainda preliminares, sem endereços de lojas; distância usa referência municipal aproximada do IBGE.\n'
    report+=policy
    (OUT/'GRAPH_REPORT.md').write_text(report,encoding='utf8')
    if G.number_of_nodes()>5000:raise SystemExit('Grafo >5000; confirmar HTML antes de publicar.')
    assert to_json(G,communities,str(OUT/'graph.json'),force=True,community_labels=labels)
    assert to_html(G,communities,str(OUT/'graph.html'),community_labels=labels)
    save_manifest(detection['files'],manifest_path=str(OUT/'manifest_consolidado.json'),root=CORPUS)
    shutil.copy2(OUT/'manifest_consolidado.json',OUT/'manifest.json')
    analysis['labels']=labels;analysis['questions']=questions
    write(f'analise_atualizacao_{RUN_DATE}.json',analysis)
    root_backup=OUT/'historico'/f'metadados_raiz_anteriores_{RUN_DATE}'
    root_backup.mkdir(exist_ok=True)
    for name,data in [('.graphify_analysis.json',analysis),('.graphify_labels.json',labels)]:
        if (ROOT/name).exists() and not (root_backup/name).exists():
            shutil.copy2(ROOT/name,root_backup/name)
        (ROOT/name).write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf8')
    if detection['total_words']>5000:
        b=run_benchmark(str(OUT/'graph.json'),corpus_words=detection['total_words'],questions=[
            'Como o BI operacional difere do TCC preditivo?',
            'Qual fonte SQL é prioritária e quais complementos antigos foram preservados?',
            'Por que o INMET precisa conciliar versões e cobertura antes da integração?'])
        write(f'benchmark_atualizacao_{RUN_DATE}.json',b)
        print_benchmark(b)
    cost=read('cost.json') if (OUT/'cost.json').exists() else dict(runs=[],total_input_tokens=0,total_output_tokens=0)
    cost['runs'].append(dict(date=datetime.now(timezone.utc).isoformat(),input_tokens=None,output_tokens=None,
                             token_usage_status='UNAVAILABLE',files=detection['total_files']))
    cost['totals_incomplete']=True
    write('cost.json',cost)
    # Validacao apos serializacao, sem operar sobre exportacoes originais.
    published=json_graph.node_link_graph(read('graph.json'),edges='links')
    assert published.number_of_nodes()==G.number_of_nodes()
    assert published.number_of_edges()==G.number_of_edges()
    for _,_,e in published.edges(data=True):
        assert e.get('confidence_score') is not None
    strings=json.dumps(read('graph.json'),ensure_ascii=False).lower()
    checks={k:k in strings for k in ['384','20','dados24-09','produtomateriaprima','id_demandasemanal']}
    checks['documentacao_atual']='atualizacao_projeto_20261010.md' in strings
    checks['bi_operacional']='opitativa_bd_operacional' in strings
    checks['fontes_externas']=all(k in strings for k in ['inmet','sidra','dtb'])
    assert all(checks.values()),checks
    write(f'verificacao_atualizacao_{RUN_DATE}.json',dict(status='VERIFICADO',nodes=G.number_of_nodes(),
        edges=G.number_of_edges(),communities=len(communities),checks=checks,
        source_files=detection['total_files'],token_usage_status='UNAVAILABLE',originals_deleted=0))
    # Preservar intermediarios dessa rodada no historico, retirando-os da raiz ativa.
    run_dir=OUT/'historico'/f'extracao_consolidada_{RUN_DATE}_{datetime.now().strftime("%H%M%S")}'
    run_dir.mkdir(exist_ok=True)
    for name in ['.graphify_detect.json','.graphify_incremental.json','.graphify_cached.json',
                 '.graphify_uncached.json','.graphify_ast_atual.json','.graphify_chunk_10.json',
                 '.graphify_extract_atual.json','.graphify_analysis_atual.json','.graphify_labels_atual.json']:
        if (OUT/name).exists():shutil.move(str(OUT/name),str(run_dir/name))
    print('PUBLICADO',G.number_of_nodes(),G.number_of_edges(),len(communities),'VERIFICADO')
    for heading in ['God Nodes','Surprising Connections','Suggested Questions']:
        start=report.find('## '+heading)
        if start>=0:
            end=report.find('\n## ',start+3)
            print(report[start:end if end>=0 else len(report)])


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('stage',choices=['build','finalize'])
    args=p.parse_args()
    if args.stage=='build':build()
    else:finalize()
