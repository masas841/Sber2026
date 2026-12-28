from pathlib import Path
import sys,hashlib,struct,json,tempfile
root=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(root/'server'),str(root/'tools')]
from config import Config
from control import check_image
from init_env import render
from provision import message
from panel import check_package
def sha(data):return hashlib.sha256(data).hexdigest()
with tempfile.TemporaryDirectory() as work:
    temp=Path(work)/'test.env'
    temp.write_text(render('https://qr.example.org','https://customer.example.org/campaign'),encoding='utf-8')
    cfg=Config.load(temp)
    assert not cfg.camera_token
    temp.write_text(render('https://qr.example.org','https://customer.example.org/campaign',True),encoding='utf-8')
    cfg=Config.load(temp)
    assert cfg.camera_token and cfg.camera_token not in (cfg.admin_token,cfg.device_token)
    for phy in (0,1):
        wire=message(cfg,phy,None)
        assert wire.startswith(b'ZCFG ') and wire.endswith(b'\n') and len(wire)<3072
        obj=json.loads(wire[5:])
        assert obj['port']==443 and obj['phy']==phy and obj['token']==cfg.device_token and cfg.admin_token not in wire.decode() and cfg.camera_token not in wire.decode()
    for folder in sorted((root/'release').glob("v*")):
        app=(folder/'firmware.bin').read_bytes()
        full=(folder/'firmware.factory.bin').read_bytes()
        manifest=json.loads((folder/'manifest.json').read_bytes())
        version=manifest['build']
        assert folder.name==f'v{version}'
        assert check_package(folder/'manifest.json',folder/'firmware.bin')==(version,len(app))
        assert app[0]==full[0x1000]==0xe9 and len(app)<0x1e0000
        assert full[0x10000:0x10000+len(app)]==app
        assert bytes.fromhex(sha(app[:-32]))==app[-32:]
        pem=(root/'keys/public.pem').read_bytes()
        assert pem in app and f'OMZ102-FW/{version:010d}/{sha(pem)[:16]}'.encode() in app
        parts={}
        for i in range(0x8000,0x8c00,32):
            magic,typ,sub,addr,size,label,flags=struct.unpack_from('<HBBII16sI',full,i)
            if magic!=0x50AA:break
            parts[label.rstrip(b'\x00').decode()]=(typ,sub,addr,size)
        assert parts['ota_0']==(0,16,0x10000,0x1e0000)
        assert parts['ota_1']==(0,17,0x1f0000,0x1e0000)
        assert parts['otadata']==(1,0,0xe000,0x2000)
        for line in (folder/'SHA256SUMS').read_text(encoding="utf-8").splitlines():
            checksum,name=line.split()
            assert sha((folder/name).read_bytes())==checksum
        check_image(cfg.public_key,manifest,app)
        for m,b in [(manifest,app[:-1]+bytes([app[-1]^1])),(dict(manifest,build=version+1),app)]:
            try:check_image(cfg.public_key,m,b)
            except ValueError:pass
            else:raise AssertionError('Modified package accepted')
        print('PASS',folder.name,'image / hash / slots / signature / modified image / modified version / panel',len(app))
print('PASS USB configuration generation, PHY 0 and 1.')
