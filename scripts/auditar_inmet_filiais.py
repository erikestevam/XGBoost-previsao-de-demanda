"""Audita estações candidatas; não altera ERP/SQLite nem aprova representatividade."""
import argparse
import calendar
import csv
import hashlib
import gzip
import json
import math
import re
import unicodedata
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILIAL_CONFIG = json.loads((ROOT/'metadata/filiais_geografia_confirmada.json').read_text(encoding='utf8'))
FILIAIS = [(b['branch'],b['municipality'],b['uf'],b['ibge']) for b in FILIAL_CONFIG['branches']]


def norm(s):
    return ''.join(c for c in unicodedata.normalize('NFKD', s.upper())
                   if not unicodedata.combining(c))


def number(s):
    try:
        v = float(s.strip().replace(',', '.'))
        return v if math.isfinite(v) and v != -9999 else None
    except (ValueError, AttributeError):
        return None


def distance(lat1, lon1, lat2, lon2):
    a, b = math.radians(lat1), math.radians(lat2)
    dlat, dlon = b - a, math.radians(lon2 - lon1)
    h = math.sin(dlat / 2)**2 + math.cos(a)*math.cos(b)*math.sin(dlon / 2)**2
    return 6371.0088 * 2 * math.asin(min(1, math.sqrt(h)))


def geometry_reference(data):
    """Centroide planar aproximado da maior área externa, não endereço/sede."""
    polygons = []
    for f in data['features']:
        g = f['geometry']
        if g['type'] == 'Polygon':
            polygons.append(g['coordinates'])
        elif g['type'] == 'MultiPolygon':
            polygons.extend(g['coordinates'])
        else:
            raise ValueError('Geometria municipal não poligonal')
    results = []
    for p in polygons:
        ring = p[0]
        cross = [(a[0]*b[1]-b[0]*a[1], a, b) for a,b in zip(ring,ring[1:])]
        total = sum(c for c,_,_ in cross)
        if total:
            results.append((abs(total), sum((a[0]+b[0])*c for c,a,b in cross)/(3*total),
                            sum((a[1]+b[1])*c for c,a,b in cross)/(3*total)))
    if not results:
        raise ValueError('Malha sem área calculável')
    _, lon, lat = max(results)
    return lat, lon


def municipal_references(out, download):
    refs = {}
    folder = out/'fontes_ibge'
    folder.mkdir(exist_ok=True)
    for branch, name, uf, code in FILIAIS:
        path = folder/f'{code}.geojson'
        url = (f'https://servicodados.ibge.gov.br/api/v3/malhas/municipios/{code}'
               '?formato=application/vnd.geo+json&qualidade=minima')
        if not path.exists() and download:
            request = urllib.request.Request(url, headers={'User-Agent':'TCC-auditoria-local/1.0'})
            with urllib.request.urlopen(request, timeout=30) as response:
                data = response.read()
            if data[:2] == b'\x1f\x8b':
                data = gzip.decompress(data)
            json.loads(data)  # rejeitar resposta inválida antes de salvar
            path.write_bytes(data)
        if path.exists():
            lat, lon = geometry_reference(json.loads(path.read_text(encoding='utf8')))
            refs[branch] = dict(latitude=lat, longitude=lon, source_url=url,
                                sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                                reference='centroide planar aproximado da maior área municipal; não localização da loja')
    return refs


def catalogue(folder):
    folder = folder.resolve()
    result = []
    for path in sorted(folder.rglob('*')):
        if path.suffix.lower() != '.csv':
            continue
        with path.open(encoding='latin1', newline='') as f:
            rows = list(csv.reader([next(f) for _ in range(8)], delimiter=';'))
        meta = {norm(r[0]).strip(': '):r[1].strip() for r in rows if len(r)>1}
        code = meta.get('CODIGO (WMO)')
        dates = re.findall(r'(\d{2}-\d{2}-\d{4})',path.name)
        if not code or len(dates)<2:
            raise ValueError(f'Metadados/período ausentes: {path.name}')
        start, end = [datetime.strptime(d,'%d-%m-%Y').date().isoformat() for d in dates[-2:]]
        result.append(dict(code=code, station=meta['ESTACAO'], uf=meta['UF'],
                           latitude=number(meta['LATITUDE']), longitude=number(meta['LONGITUDE']),
                           altitude=number(meta.get('ALTITUDE')), start=start, end=end,
                           year=int(start[:4]), source=str(path.relative_to(ROOT)), path=path))
    return result


def observations(rec):
    obs = {}
    duplicates = invalid = 0
    with rec['path'].open(encoding='latin1',newline='') as f:
        for _ in range(8): next(f)
        reader = csv.reader(f,delimiter=';')
        header = [norm(s) for s in next(reader)]
        indices = {
            'temperatura':next(i for i,s in enumerate(header) if s.startswith('TEMPERATURA DO AR - BULBO SECO')),
            'precipitacao':next(i for i,s in enumerate(header) if s.startswith('PRECIPITACAO TOTAL')),
            'umidade':next(i for i,s in enumerate(header) if s.startswith('UMIDADE RELATIVA DO AR')),
            'vento':next(i for i,s in enumerate(header) if s.startswith('VENTO, VELOCIDADE HORARIA')),
        }
        for row in reader:
            if not row or not row[0].strip():continue
            try:
                dt = datetime.strptime(row[0]+' '+row[1].split()[0],'%Y/%m/%d %H%M')
            except ValueError:
                invalid += 1
                continue
            values = tuple(number(row[i]) for i in indices.values())
            if dt in obs:duplicates += 1
            obs[dt] = values
    return obs, duplicates, invalid


def audit_versions(recs):
    # Preferir maior intervalo nominal, depois maior arquivo; conflitos ficam explícitos.
    selected = max(recs,key=lambda r:(r['end'], -datetime.fromisoformat(r['start']).timestamp(),r['path'].stat().st_size))
    obs, duplicates, invalid = observations(selected)
    comparisons = []
    for r in recs:
        if r is selected:continue
        other, dup, bad = observations(r)
        common = obs.keys() & other.keys()
        differences = sum(obs[k]!=other[k] for k in common)
        comparisons.append(dict(source=r['source'], overlap_hours=len(common),
                                differing_hours=differences, hours_only_in_other=len(other.keys()-obs.keys()),
                                duplicates=dup, invalid_timestamps=bad))
    start = datetime.fromisoformat(selected['start'])
    end = datetime.fromisoformat(selected['end']).replace(hour=23)
    expected = int((end-start).total_seconds()/3600)+1
    in_period = {k:v for k,v in obs.items() if start<=k<=end}
    summary = dict(code=selected['code'],year=selected['year'],source=selected['source'],
                   sha256=hashlib.sha256(selected['path'].read_bytes()).hexdigest(),
                   start=selected['start'],end=selected['end'],expected_hours=expected,
                   observed_unique_hours=len(in_period),missing_timestamps=expected-len(in_period),
                   duplicates=duplicates,invalid_timestamps=invalid,
                   outside_nominal_period=len(obs)-len(in_period), comparisons=comparisons)
    for i, metric in enumerate(['temperatura','precipitacao','umidade','vento']):
        valid = sum(v[i] is not None for v in in_period.values())
        longest = current = 0
        from datetime import timedelta
        dt = start
        while dt <= end:
            current = current+1 if dt not in in_period or in_period[dt][i] is None else 0
            longest = max(longest,current)
            dt += timedelta(hours=1)
        summary[metric] = dict(valid_hours=valid, missing_hours=expected-valid,
                               coverage=valid/expected,longest_missing_run_hours=longest)
    summary['overlap_conflict'] = any(c['differing_hours'] or c['hours_only_in_other'] for c in comparisons)
    return summary


def run(args):
    out = args.output
    out.mkdir(parents=True,exist_ok=True)
    points_path=getattr(args,'points',None)
    if points_path:
        point_data=json.loads(points_path.read_text(encoding='utf8'))
        refs={b['branch']:b for b in point_data['branches']}
        assert len(refs)==len(point_data['branches']), 'Filial duplicada nos pontos'
        assert set(refs)=={b[0] for b in FILIAIS}, 'Informar pontos de todas as lojas 2–6'
        for b in refs.values():
            assert -90<=b['latitude']<=90 and -180<=b['longitude']<=180
    else:
        refs = municipal_references(out,args.download_ibge)
    records = catalogue(args.inmet)
    stations = {}
    for r in records:
        if r['latitude'] is not None and r['longitude'] is not None:
            if r['code'] not in stations or r['end']>stations[r['code']]['end']:
                stations[r['code']] = r
    rankings = {}
    codes = {'A617','A632','A735','A867'}
    for branch,_,_,_ in FILIAIS:
        if branch not in refs:continue
        ref = refs[branch]
        nearest = sorted((distance(ref['latitude'],ref['longitude'],s['latitude'],s['longitude']),code)
                         for code,s in stations.items())[:args.nearest]
        rankings[branch]=nearest
        codes.update(code for _,code in nearest)
    summaries = []
    for code in sorted(codes):
        for year in [2024,2025,2026]:
            recs = [r for r in records if r['code']==code and r['year']==year]
            if recs:summaries.append(audit_versions(recs))
    by_code = {code:[s for s in summaries if s['code']==code] for code in codes}
    choices = []
    for branch,name,uf,ibge in FILIAIS:
        candidates = []
        for km, code in rankings.get(branch,[]):
            years = by_code[code]
            eligible = (len(years)==3 and km<=100 and all(
                s['temperatura']['coverage']>=.90 and s['precipitacao']['coverage']>=.90
                and not s['overlap_conflict'] and not s['duplicates'] and not s['invalid_timestamps']
                for s in years))
            candidates.append(dict(code=code,station=stations[code]['station'],uf=stations[code]['uf'],
                                   station_altitude_m=stations[code]['altitude'],
                                   distance_from_reference_km=round(km,2),
                                   passes_temperature_only_rule=(len(years)==3 and km<=100 and all(
                                       s['temperatura']['coverage']>=.90 and not s['overlap_conflict']
                                       and not s['duplicates'] and not s['invalid_timestamps'] for s in years)),
                                   passes_preliminary_coverage_rule=eligible))
        qualified = [c for c in candidates if c['passes_preliminary_coverage_rule']]
        temperature_only = [c for c in candidates if c['passes_temperature_only_rule']]
        choices.append(dict(branch=branch,municipality=name,uf=uf,ibge=ibge,
                            geographic_reference=refs.get(branch),candidates=candidates,
                            suggested_candidate=qualified[0]['code'] if qualified else None,
                            suggested_temperature_candidate=temperature_only[0]['code'] if temperature_only else None,
                            address_received=next(b['address'] for b in FILIAL_CONFIG['branches'] if b['branch']==branch),
                            status='PRELIMINAR: representatividade climática pendente' if points_path else 'PRELIMINAR: coordenadas do endereço e representatividade pendentes'))
    payload = dict(generated_at_utc=datetime.now(timezone.utc).isoformat(),
                   method=('Pontos das filiais; haversine; candidatos climáticos não definitivos' if points_path else 'Centroides municipais aproximados IBGE; haversine; candidatos não definitivos'),
                   coverage_rule='três anos presentes; >=90% temperatura e chuva por intervalo nominal; <=100km; sem conflitos/duplicações',
                   limitations=['Distância não comprova representatividade climática.',
                                'Cobertura agregada pode esconder lacunas em meses críticos; ver maior sequência ausente.',
                                '2026 é parcial, não ano completo; futuro ETL deve respeitar corte ERP e dias locais.',
                                'Não imputar ausências como zero; não juntou versões conflitantes.',
                                'Coordenadas de referência não aprovam representatividade climática; nenhuma associação meteorológica definitiva.'],
                   files_scanned=len(records),station_codes=len(stations),branches=choices,
                   station_year_audits=summaries, sqlite_modified=False)
    (out/'auditoria.json').write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding='utf8')
    lines=['# Auditoria preliminar INMET por filial','',
           'Mapeamento confirmado: filial 5 São José do Rio Preto/SP; filial 6 Sombrio/SC.',
           'Não altera SQLite, ERP, saldos nem o modelo. '+('Distâncias recalculadas pelos pontos das filiais.' if points_path else 'Referências municipais não são endereços de lojas.'),
           'Regra exploratória: três anos presentes, >=90% de temperatura e chuva, até 100 km, sem conflitos entre versões.',
           'A regra não valida representatividade; conferir lacunas por mês e localização/altitude antes de aprovar.', '',
           '| Filial | Município | Temperatura + chuva | Apenas temperatura | Situação |','|---|---|---|---|---|']
    for b in choices:
        lines.append(f"| {b['branch']} | {b['municipality']}/{b['uf']} | {b['suggested_candidate'] or 'nenhuma pela regra'} | {b['suggested_temperature_candidate'] or 'nenhuma pela regra'} | representatividade pendente |")
    lines += ['', '## Distâncias preliminares e altitudes','',
              ('Distâncias desde os pontos das filiais; altitude é da estação, não da loja.' if points_path else 'Distâncias desde referência municipal; altitude é da estação, não da loja.'),
              'Escolher a mais próxima que passa a cobertura não prova equivalência climática, especialmente entre litoral/vale e serra.', '',
              '| Filial | Estação | Município estação | Distância (km) | Altitude estação (m) | Passou temperatura/chuva |',
              '|---|---|---|---|---|---|']
    for b in choices:
        for c in b['candidates']:
            lines.append(f"| {b['branch']} | {c['code']} | {c['station']} | {c['distance_from_reference_km']} | {c['station_altitude_m']} | {c['passes_preliminary_coverage_rule']} |")
    if points_path:
        lines += ['', '## Proveniência dos pontos', '',
                  'Filial 3: usuário confirmou o ponto da Farmes como o mesmo local da loja. Filiais 4–6: pontos dos links fornecidos. Filial 2: candidato OSM de endereço correspondente. Nenhuma coordenada foi substituída pelo centro da câmera do Google Maps.', '',
                  '| Filial | Latitude | Longitude | Fonte |','|---|---|---|---|']
        for b in choices:
            ref=b['geographic_reference']
            lines.append(f"| {b['branch']} | {ref['latitude']} | {ref['longitude']} | {ref['source_url']} |")
    lines += ['', '## Cobertura das estações auditadas','',
              '| Estação | Ano | Temperatura | Chuva | Maior lacuna temperatura (h) | Conflito versões |',
              '|---|---|---|---|---|---|']
    for s in summaries:
        lines.append(f"| {s['code']} | {s['year']} | {s['temperatura']['coverage']:.1%} | {s['precipitacao']['coverage']:.1%} | {s['temperatura']['longest_missing_run_hours']} | {s['overlap_conflict']} |")
    lines += ['', '## Próximos passos','',
              '1. Revisar altitude, exposição e representatividade climática dos pontos/estações; geografia não substitui essa avaliação.',
              '2. Examinar cobertura por mês e escolher alternativa datada nos períodos sem cobertura.',
              '3. Implementar ETL com chave estação/data/hora, versão, UTC e cobertura; agregação local diária/semanal.',
              '4. Integrar somente observações conhecidas até a origem da previsão, nunca clima futuro observado.',
              '5. Manter clima fora do modelo principal até validar as associações e realizar comparação temporal.',
              '', ('Fonte geográfica: pontos fornecidos pelo usuário, metadados com URLs e coordenadas.' if points_path else 'Fonte geográfica: https://servicodados.ibge.gov.br/api/docs/malhas?versao=3'),
              'Fontes meteorológicas: arquivos locais em Inmet/; caminhos e SHA-256 em auditoria.json.',
              '', '## Reprodução','',
              '`python scripts/auditar_inmet_filiais.py --download-ibge` (acesso de rede apenas ao IBGE).',
              'Sem a opção de download, reutiliza GeoJSON já recebido. Pode informar --nearest para ampliar a lista.',
              'Arquivos de origem nunca são apagados. Para pontos: --points metadata/pontos_filiais_20261015.json --output output/auditoria_inmet_filiais/20261015.']
    (out/'RELATORIO.md').write_text('\n'.join(lines),encoding='utf8')
    print(json.dumps(dict(files=len(records),stations=len(stations),audits=len(summaries),
                          choices=[(b['branch'],b['suggested_candidate']) for b in choices]),ensure_ascii=False))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--inmet',type=Path,default=ROOT/'Inmet')
    p.add_argument('--output',type=Path,default=ROOT/'output/auditoria_inmet_filiais/20261010')
    p.add_argument('--download-ibge',action='store_true')
    p.add_argument('--points',type=Path,help='JSON de pontos por filial; substitui as referências municipais')
    p.add_argument('--nearest',type=int,default=8)
    run(p.parse_args())
