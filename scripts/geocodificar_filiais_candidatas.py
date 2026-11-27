"""Consulta pontual Nominatim; salva candidatos, nunca aprova coordenadas automaticamente."""
import gzip
import argparse
import json
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'output/auditoria_inmet_filiais/20261010/geocodificacao'


def run(simplify=False):
    OUT.mkdir(parents=True,exist_ok=True)
    branches=json.loads((ROOT/'metadata/filiais_geografia_confirmada.json').read_text(encoding='utf8'))['branches']
    for b in branches:
        original=OUT/f"filial_{b['branch']}.json"
        if simplify and original.exists():
            prior=json.loads(original.read_text(encoding='utf8'))
            if prior.get('candidates'):continue
        path=OUT/f"filial_{b['branch']}{'_simplificada' if simplify else ''}.json"
        if path.exists():continue  # cache, não repetir consulta pública
        simplified={3:'357 Avenida Vieira Machado, Muqui, ES',
                    4:'Shopping Moda Brasil, Colatina, ES',
                    5:'201 Rua Doutor Waldemar Buchala, São José do Rio Preto, SP',
                    6:'Shopping Litoral Sul, Sombrio, SC'}
        query=simplified.get(b['branch'],b['address']) if simplify else b['address']
        params=dict(q=query+', Brasil',format='jsonv2',addressdetails=1,limit=3,countrycodes='br')
        url='https://nominatim.openstreetmap.org/search?'+urllib.parse.urlencode(params)
        req=urllib.request.Request(url,headers={'User-Agent':'TCC-Local-Filial-Weather-Audit/1.0 (one-off address verification)'})
        try:
            with urllib.request.urlopen(req,timeout=30) as r:data=r.read()
            if data[:2]==b'\x1f\x8b':data=gzip.decompress(data)
            candidates=json.loads(data)
            payload=dict(branch=b['branch'],address_source='user',query=query,original_address=b['address'],source_url=url,
                         queried_at_utc=datetime.now(timezone.utc).isoformat(),
                         status='CANDIDATOS_PENDENTES_REVISAO' if candidates else 'SEM_RESULTADO_ENDERECO',
                         coordinate_approved=False,candidates=candidates,
                         attribution='© OpenStreetMap contributors, ODbL')
        except Exception as e:
            payload=dict(branch=b['branch'],status='CONSULTA_FALHOU',coordinate_approved=False,error=str(e))
        path.write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding='utf8')
        print(b['branch'],payload['status'],len(payload.get('candidates',[])))
        time.sleep(1.1)  # política Nominatim: no máximo 1 requisição/segundo


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--confirmar-envio-enderecos',action='store_true',
                   help='Autoriza enviar estes cinco endereços comerciais ao Nominatim/OSM. Consulte https://operations.osmfoundation.org/policies/nominatim/')
    p.add_argument('--simplificar-consulta',action='store_true',help='Retira complemento ou busca shopping pelo nome; nunca aceita resultado automaticamente.')
    args=p.parse_args()
    if not args.confirmar_envio_enderecos:
        p.error('Não houve envio. Requer autorização específica para compartilhar os endereços com Nominatim/OSM.')
    run(args.simplificar_consulta)
