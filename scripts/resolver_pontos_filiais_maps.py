"""Resolve links fornecidos pelo usuário; não confunde centro de câmera com ponto."""
import json
import re
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
LINKS={3:'https://maps.app.goo.gl/MFqG5fuCLDFR9ZdGA',
       4:'https://maps.app.goo.gl/LFvWtoEt3N41VgfR7',
       5:'https://maps.app.goo.gl/ZYcUFtnwDVLr4zAx5',
       6:'https://maps.app.goo.gl/6TM7GyviwG94UWgQA'}


def point_from_url(url):
    decoded=urllib.parse.unquote(url)
    points=set(re.findall(r'!3d(-?\d+(?:\.\d+)?)!4d(-?\d+(?:\.\d+)?)',decoded))
    if len(points)==1:
        lat,lon=map(float,next(iter(points)))
        if -90<=lat<=90 and -180<=lon<=180:
            return {'latitude':lat,'longitude':lon,'method':'coordenadas do ponto !3d/!4d; não câmera @'}
    query=urllib.parse.parse_qs(urllib.parse.urlparse(decoded).query)
    for key in ['query','q']:
        values=query.get(key,[])
        if values and re.fullmatch(r'-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?',values[0]):
            lat,lon=map(float,values[0].split(','))
            if -90<=lat<=90 and -180<=lon<=180:
                return {'latitude':lat,'longitude':lon,'method':'coordenadas explícitas na consulta do mapa'}
    return None


def run():
    out=ROOT/'output/auditoria_inmet_filiais/20261015'
    out.mkdir(parents=True,exist_ok=True)
    for branch,url in LINKS.items():
        path=out/f'filial_{branch}_maps.json'
        if path.exists():
            print(path.read_text(encoding='utf8'))
            continue
        rec={'branch':branch,'supplied_by':'user','source_url':url,
             'retrieved_at_utc':datetime.now(timezone.utc).isoformat()}
        try:
            req=urllib.request.Request(url,headers={'User-Agent':'Mozilla/5.0'})
            with urllib.request.urlopen(req,timeout=30) as response:
                final=response.geturl()
            rec['resolved_url']=final
            rec['point']=point_from_url(final)
            rec['status']='POINT_EXTRACTED' if rec['point'] else 'POINT_NOT_EXTRACTED'
        except Exception as e:
            rec.update(status='REQUEST_FAILED',error=str(e))
        path.write_text(json.dumps(rec,ensure_ascii=False,indent=2),encoding='utf8')
        print(json.dumps(rec,ensure_ascii=False))


if __name__=='__main__':run()
