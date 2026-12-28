"""Generate per-install secrets without putting them on the command line."""
import argparse,os,secrets,sys
from pathlib import Path
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'server'))
from config import https_url
def render(origin,destination,camera=False):
    env={'PUBLIC_ORIGIN':origin,'SBER_URL':destination}
    if any(c in (origin+destination) for c in '\n\r'): raise ValueError('Newline')
    env['PUBLIC_ORIGIN']=https_url(env,'PUBLIC_ORIGIN')
    https_url(env,'SBER_URL')
    if destination.rstrip('/') in (origin.rstrip('/')+'/go',origin.rstrip('/')+'/device'):
        raise ValueError("Invalid landing destination")
    env.update(DEVICE_TOKEN=secrets.token_hex(32),ADMIN_TOKEN=secrets.token_hex(32),
      OTA_PUBLIC_KEY=(root/'keys/public.pem').as_posix(),PORT='18764',ADMIN_PORT='18765',COOLDOWN_MS='3000')
    if camera: env['CAMERA_TOKEN']=secrets.token_hex(32)
    return ''.join(k+'='+v+'\n' for k,v in env.items())
def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--origin',required=True)
    parser.add_argument('--landing',required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--camera',action='store_true',help='Generate a separate credential and enable /event')
    args=parser.parse_args()
    target=args.output.resolve()
    data=render(args.origin,args.landing,args.camera)
    if target.is_relative_to(root):raise SystemExit('Use a private path outside the kit folder.')
    target.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    try:
        with os.fdopen(os.open(target, os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),'w',encoding='utf-8') as file:file.write(data)
    except FileExistsError:raise SystemExit('File exists. Credentials unchanged.')
    print('Created private configuration. Keep it outside the distribution.')
if __name__=='__main__': main()
