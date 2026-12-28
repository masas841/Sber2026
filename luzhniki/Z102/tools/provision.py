"""Configure the controller over its USB console after the first flash. No secret in CLI arguments."""
import argparse,json,sys,time
from pathlib import Path
from urllib.parse import urlsplit
from serial import Serial
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'server'))
from config import Config

def message(cfg,phy,ca):
    url=urlsplit(cfg.origin)
    host=url.hostname
    if not host or len(host)>127 or ':' in host or host.lower() in ('localhost','0.0.0.0') or host.startswith('127.'):
        raise ValueError('Specify a hostname reachable from the Z102, not localhost')
    pem=ca.read_text(encoding="ascii").strip()+'\n' if ca else ''
    if pem and (not pem.startswith('-----BEGIN CERTIFICATE-----') or len(pem)>2303 or
            not pem.endswith('-----END CERTIFICATE-----') or 'PRIVATE KEY' in pem):
        raise ValueError('Use one PEM root certificate (max 2303 bytes)')
    payload=json.dumps(dict(host=host,port=url.port or 443,phy=phy,ca=pem,token=cfg.device_token),
                       separators=(',',':'),ensure_ascii=True)
    data=b'ZCFG '+payload.encode('ascii')+b'\n'
    if len(data)>3060:raise ValueError('Config too long')
    return data

def info(u):
    for _ in range(8):
        u.write(b'\nZINFO\n')
        line=u.read_until(b'\n',768)
        if line.startswith(b'OMZ102 '):
            print(line.decode('ascii','replace').strip())
            return
    raise SystemExit('No OMZ102 response on USB; configuration was not sent.')

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--port',required=True)
    parser.add_argument('--env',type=Path,default=ROOT/'server/.env')
    parser.add_argument('--ca',type=Path,help='Optional custom TLS root CA (not the OTA key)')
    parser.add_argument('--phy',type=int,choices=[0,1],default=1)
    parser.add_argument('--info',action='store_true')
    a=parser.parse_args()
    if not a.info:
        cfg=Config.load(a.env)
        if cfg.device_token!=cfg.device_token.lower():raise SystemExit('Lowercase DEVICE_TOKEN required')
        data=message(cfg,a.phy,a.ca)
    with Serial(a.port,115200,timeout=2,write_timeout=4) as u:
        time.sleep(2.5)
        u.reset_input_buffer()
        info(u)
        if a.info:return
        u.write(data);u.flush()
        stop=time.monotonic()+18
        while time.monotonic()<stop:
            response=u.readline().strip()
            if response==b'ZCFG OK':print('Saved. Controller restarting.');return
            if response==b'ZCFG REJECTED':raise SystemExit('Configuration refused (format, OTA or storage)')
        raise SystemExit('No confirmation. Use --info to verify before retrying.')
if __name__=='__main__':main()
