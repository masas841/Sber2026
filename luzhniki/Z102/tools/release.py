"""Build, sign and verify releases. Never copy a private signing key to the server."""
from pathlib import Path
import argparse, os, gzip, hashlib, json, shutil, subprocess
from cryptography.hazmat.primitives import serialization as ser, hashes
from cryptography.hazmat.primitives.asymmetric import ec

root = Path(__file__).resolve().parents[1]
src = root/'firmware'
public = root/'keys/public.pem'
def digest(data):
    return hashlib.sha256(data).hexdigest()

def pubbytes(key):
    return key.public_key().public_bytes(ser.Encoding.PEM,ser.PublicFormat.SubjectPublicKeyInfo)

def init(path):
    if path.exists() or public.exists() or path.is_relative_to(root):
        raise SystemExit('Refusing to overwrite a key or create one in the release tree')
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    key=ec.generate_private_key(ec.SECP256R1())
    with os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'wb') as f:
        f.write(key.private_bytes(ser.Encoding.PEM,ser.PrivateFormat.PKCS8,ser.NoEncryption()))
    public.parent.mkdir(exist_ok=True)
    public.write_bytes(pubbytes(key))

def pack_web():
    raw=(src/'web/index.html').read_bytes()
    blob=gzip.compress(raw,compresslevel=9,mtime=0)
    assert gzip.decompress(blob)==raw
    lines=[",".join(f"0x{i:02x}" for i in blob[n:n+24]) for n in range(0,len(blob),24)]
    (src/'src/web_asset.h').write_bytes(("// Generated from web/index.html by tools/release.py\n#pragma once\nstatic const unsigned char webAsset[] = {\n"+",\n".join(lines)+"\n};\n").encode())
    return blob

def build(path,number,wired=False):
    if not 1<=number<=2147483647: raise SystemExit('Invalid build')
    key=ser.load_pem_private_key(path.read_bytes(),password=None)
    if pubbytes(key)!=public.read_bytes(): raise SystemExit("Key does not match public.pem")
    folder=root/'release'/('v'+str(number))
    if folder.exists(): raise SystemExit('Immutable release exists. Choose a new build.')
    pem=public.read_bytes().decode('ascii')
    stamp=f'OMZ102-FW/{number:010d}/{digest(public.read_bytes())[:16]}'
    (src/'src/identity.h').write_bytes(('#pragma once\n#define BUILD_ID '+str(number)+'U\n#define BUILD_STAMP "'+stamp+'"\nstatic const char otaPublic[] = R"KEY('+pem+')KEY";\n').encode())
    web=pack_web()
    profile='z102_wire' if wired else 'z102'
    subprocess.run(['pio','run','-e',profile,'-j','8'],cwd=src,check=True,env={**os.environ,'PYTHONUTF8':'1'})
    dist=src/'.pio/build'/profile
    data=(dist/'firmware.bin').read_bytes()
    full=(dist/'firmware.factory.bin').read_bytes()
    if web not in data or data[0]!=0xe9 or len(data)>0x1e0000 or stamp.encode() not in data or full[0x10000:0x10000+len(data)]!=data:
        raise SystemExit('Unexpected image')
    sha=digest(data)
    msg=f'OMZ102:1:{number}:{len(data)}:{sha}'.encode()
    alg=ec.ECDSA(hashes.SHA256())
    sig=key.sign(msg,alg)
    key.public_key().verify(sig,msg,alg)
    folder.mkdir(parents=True)
    for name in ['firmware.bin','firmware.factory.bin']:
        shutil.copyfile(dist/name,folder/name)
    manifest={'build':number,'size':len(data),'sha256':sha,'signature':sig.hex()}
    (folder/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n',encoding='utf-8')
    sums=''.join(digest(p.read_bytes())+'  '+p.name+'\n' for p in sorted(folder.iterdir()))
    (folder/'SHA256SUMS').write_text(sums,encoding='utf-8')
    print(f'Build {number}, {len(data)} bytes, SHA-256 {sha}')
if __name__=='__main__':
    cli=argparse.ArgumentParser()
    cli.add_argument('action',choices=['init','build'])
    cli.add_argument('--key',type=Path,required=True)
    cli.add_argument('--number',type=int)
    cli.add_argument('--wired',action='store_true',help='Use wired radar only, no Bluetooth library')
    a=cli.parse_args()
    if a.action=='init': init(a.key.resolve())
    elif a.number: build(a.key.resolve(),a.number,a.wired)
    else: cli.error('Specify --number')
