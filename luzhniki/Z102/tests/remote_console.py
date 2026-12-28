"""End-to-end tests with an isolated WSS controller and no live recipients."""
import asyncio,json,os,secrets,sys,tempfile,time
from pathlib import Path
from types import SimpleNamespace
from aiohttp import web, ClientSession, WSMsgType
from playwright.async_api import async_playwright,expect
from cryptography.hazmat.primitives.serialization import load_pem_public_key
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'server'))
from server import public_app
from config import Config
from control import Controller
from remote_ui import Monitor
updates=root/'release/v11'
zone=dict(xmin=-750,xmax=750,ymin=500,ymax=3500)

def sample(build):
    d=dict(build=build,pending=False,uptime=200,heap=65000,ip='192.168.1.67',frames=1800,
       scene=2,dimmer=180,zoom=128,focus=128,mode='all',cooldown=1400,input=False,last='sensor',triggers=5)
    if build>=14:d.update(mode="sensor",color1=0,color2=0,color3=2,color4=3)
    if build>=11:d.update(angle1=0,angle2=90,angle3=180,angle4=270)
    if build>=10:
        d.update(radar=dict(kind='radar',zone=dict(zone),targets=[[1,-200,1100,-20],[3,1160,2400,50]],
            online=1,armed=0,occupied=1,frames=100,gaps=0,link='uart',wireMs=12,bleMs=60,
            wireFrames=110,bleFrames=67,switches=0,bleState='streaming',bleRSSI=-45,bleEnabled=1))
    return d

async def connect(client,url,key,build):
    ws=await client.ws_connect(url+'/device',headers={'Authorization':'Bearer '+key})
    data=sample(build)
    await ws.send_json(dict(op='hello',**data))
    assert (await ws.receive_json(timeout=5))['op']=='welcome'
    return ws,data

async def simulate(ws,data,commands):
    while not ws.closed:
        try:msg=await ws.receive(timeout=.25)
        except asyncio.TimeoutError:
            data['frames']+=8
            await ws.send_json(dict(op='status',**data));continue
        if msg.type!=WSMsgType.TEXT:return
        cmd=msg.json()
        if cmd['op']=='welcome':continue
        commands.append(cmd)
        if cmd['op']=='input':
            s=cmd['settings']
            data.update(mode=s['mode'],cooldown=s['cooldown'])
            data['radar'].update(kind=s['kind'],zone=s['zone'])
        elif cmd['op'] in ('set','mode'):
            data.update({k:v for k,v in cmd.items() if k in data})
        else:raise AssertionError(cmd['op'])
        await asyncio.sleep(.15)
        await ws.send_json(dict(op='ack',id=cmd['id'],ok=True,reason='applied',**data))

def check_monitor():
    os.environ.pop("Z102_STATE",None)
    c=SimpleNamespace(online=False,state=sample(10),busy=None,radar_at=0)
    m=Monitor(c);m.target=('test','test')
    for i in range(25):m.tick(i)
    assert not m.active and not m.history
    c.online=True
    for i in range(25,35):c.state['frames']+=1;c.radar_at=i;m.tick(i)
    c.state['radar'].update(link='ble',wireMs=1100)
    for i in range(35,46):c.radar_at=i;m.tick(i)
    assert m.active=={'wire'}
    c.state['radar'].update(link='uart',wireMs=5,bleMs=-1)
    for i in range(46,85):c.radar_at=i;m.tick(i)
    assert m.active=={'backup','dmx'}
    c.state['radar'].update(online=0,link='none',targets=[])
    for i in range(85,105):m.tick(i)
    assert 'radar' in m.active
    c.online=False
    for i in range(105,125):m.tick(i)
    assert 'offline' not in m.active
    m.tick(125);m.tick(126);assert 'offline' in m.active
    c.online=True;c.state=sample(10)
    for i in range(127,134):c.radar_at=i;c.state['frames']+=1;m.tick(i)
    assert not m.active and len(m.history)==11 and m.outbox.qsize()==10 and 'Первое подключение' in m.history[-1]['message']
    print('PASS incident thresholds, duplicate suppression, notifications queue and recovery')
    with tempfile.TemporaryDirectory() as directory:
        os.environ['Z102_STATE']=directory
        c.cfg=SimpleNamespace(telegram_file=None)
        try:
            f=Monitor(c);f.load();f.tick(134)
            assert f.storage_ok and f.observed
            assert f.telegram=='off' and len(f.history)==1
            f.applied("input",dict(settings=dict(zone=zone,kind="radar",mode="sensor",cooldown=1250)))
            for i in range(70):f.applied("set",dict(dimmer=i))
            f.applied("reboot",{})
            g=Monitor(c);g.load()
            assert g.observed and g.history==f.history and len(g.history)==64
            assert g.storage_ok and g.last_build==10
            assert all(s not in g.journal.read_text(encoding="utf-8") for s in ("targets","token","192.168.1.67"))
            print("PASS bounded journal persistence, no targets or credentials")
        finally:os.environ.pop('Z102_STATE',None)

async def check_api(client,url,key,device):
    headers={'X-OM':'1','Origin':url}
    async def post(op,body={},hdr=None):
        return await client.post(url+'/z102/api/'+op,headers=headers if hdr is None else hdr,json=body)
    assert (await post('status')).status==401
    assert (await post('login',{'key':key},{'Origin':'https://localhost','X-OM':'1'})).status==403
    assert (await post('login',{'key':'wrong'})).status==401
    headers['Authorization']='Bearer '+(await (await post('login',{'key':key})).json())['session']
    assert (await post('reboot')).status==503
    ws,d=await connect(client,url,device,6)
    fields=dict(zone=zone,kind='radar',mode='sensor',cooldown=1200)
    assert (await post('input',fields)).status==409
    j=asyncio.create_task(post('mode',dict(mode='sensor',cooldown=1200)))
    cmd=await ws.receive_json(timeout=3);assert cmd['op']=='mode'
    d.update(mode='sensor',cooldown=1200)
    await ws.send_json(dict(op='ack',id=cmd['id'],ok=True,**d))
    assert (await j).status==200
    async def upload(image):
        return await client.post(url+'/z102/api/ota',headers={**headers,'Content-Type':'application/octet-stream',
           'X-Manifest':json.dumps(json.loads((updates/'manifest.json').read_text()))},data=image)
    image=(updates/'firmware.bin').read_bytes()
    assert (await upload(image[:-1])).status==400
    j=asyncio.create_task(upload(image))
    cmd=await ws.receive_json(timeout=5)
    assert cmd['op']=='ota' and cmd['build']==11
    for offset in range(0,len(image),8192):
        await ws.send_json(dict(op='progress',id=cmd['id'],offset=offset))
        block=await ws.receive_bytes(timeout=4)
        assert int.from_bytes(block[:4],'big')==offset and block[4:]==image[offset:offset+8192]
    await ws.send_json(dict(op='ack',id=cmd['id'],ok=True))
    assert (await j).status==200
    await ws.close();await asyncio.sleep(.1)
    ws,d=await connect(client,url,device,10)
    assert (await post("set",dict(angle2=90))).status==409
    for bad in (-3,1,359,363,True,"90"):
        assert (await post("set",dict(angle3=bad))).status==400
    await post('status')
    await ws.send_json(dict(op='status',**d));assert (await ws.receive_json())['watch']
    assert (await post('input',dict(fields,zone=dict(zone,ymax=520)))).status==400
    j=asyncio.create_task(post('input',fields))
    cmd=await ws.receive_json(timeout=3)
    assert (await post('input',fields)).status==409
    await ws.send_json(dict(op='ack',id=cmd['id'],ok=True,**d))
    assert (await j).status==502
    await ws.close();await asyncio.sleep(.1)
    assert not (await (await post('status')).json())['device']
    await post('logout')
    assert (await post('status')).status==401
    print('PASS auth, offline, v6 settings, signed v11 binary OTA, bad signature, v10 watch, limits, duplicates, ACK mismatch, logout')
async def browser_checks(client,url,key,device,folder):
    errors=[]
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(headless=True,args=['--no-proxy-server','--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'])
        for width,h in [(1366,930),(320,680),(390,844)]:
            page=await browser.new_page(viewport={'width':width,'height':h},reduced_motion='reduce')
            page.set_default_timeout(5500)
            page.on('pageerror',lambda e:errors.append(str(e)))
            page.on('console',lambda m:errors.append(m.text) if 'Content Security Policy' in m.text else None)
            await page.goto(url+'/z102/')
            async def check(name):
                assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth'),(name,width)
                await page.screenshot(path=folder/f'{name}{width}.png',full_page=True)
            await check('login')
            await page.fill('#key',key)
            await page.keyboard.press('Enter')
            await expect(page.locator('#health')).to_have_text('Плата вне сети')
            assert await page.is_disabled('#savezone')
            ws,d=await connect(client,url,device,14);commands=[]
            sim=asyncio.create_task(simulate(ws,d,commands))
            await expect(page.locator('#dots circle')).to_have_count(2)
            await check('map')
            await page.fill('#xmin','-1234');await page.wait_for_timeout(600)
            assert await page.input_value('#xmin')=='-1234'
            await page.locator('#savezone').evaluate('b=>{b.click();b.click()}')
            await expect(page.locator('#msg')).to_contain_text('подтвердила')
            assert d['radar']['zone']['xmin']==-1234 and len(commands)==1
            await page.click('#draw');await page.keyboard.press('Escape')
            await expect(page.locator('#draw')).to_have_attribute('aria-pressed','false')
            if width>700:
                await page.click('#draw')
                p=await page.locator('#plot').bounding_box()
                await page.mouse.move(p['x']+.4*p['width'],p['y']+.36*p['height'])
                await page.mouse.down()
                await page.mouse.move(p['x']+.6*p['width'],p['y']+.7*p['height'],steps=5)
                await page.mouse.up()
                assert await page.input_value('#xmin')!='-1234'
                await page.click('#cancelzone')
                assert await page.input_value('#xmin')=='-1234'
            d['radar'].update(link='ble',wireMs=1070)
            await expect(page.locator('#link')).to_have_text('BLE')
            await page.click('[data-page=light]');await check('light')
            await page.fill('#angle4','271')
            await page.click('[data-preview="4"]')
            assert len(commands)==1
            await page.press('#angle4','Escape')
            await expect(page.locator('#angle4')).to_have_value('270')
            await expect(page.locator('#mode')).to_be_hidden()
            await page.select_option('#color4','5')
            await page.press('#angle4','ArrowDown')
            await page.wait_for_timeout(.7*1000)
            assert await page.input_value('#angle4')=='267'
            await page.locator('[data-preview="4"]').evaluate("b=>{b.click();b.click()}")
            await expect(page.locator('#msg')).to_contain_text('подтвердила')
            assert len(commands)==2 and d['scene']==4 and d['angle4']==267 and d['angle1']==0 and d['color4']==5 and d['color3']==2
            await page.fill('#dimmer','135')
            await page.click('#savelight')
            await expect(page.locator('#msg')).to_contain_text('подтвердила')
            assert d['dimmer']==135 and 'scene' not in commands[-1]
            await page.click('[data-page=service]');await expect(page.locator('#events')).to_contain_text('яркость 135');await check('service')
            await page.click('[data-page=radar]');await ws.close();await sim
            await expect(page.locator('#dots circle')).to_have_count(0)
            assert await page.is_disabled('#draw')
            await page.click('#out')
            await expect(page.locator('#key')).to_be_focused()
            assert not await page.input_value('#key')
            await page.close()
            print('PASS Chromium, keyboard, reduced motion, login, map, limits, scene, BLE, disconnect',width)
        await browser.close()
    assert not errors,errors[:2]

async def main(folder):
    import socket
    check_monitor()
    sock=socket.socket()
    sock.bind(('127.0.0.1',0))
    port=sock.getsockname()[1]
    url=f'http://127.0.0.1:{port}'
    key,device,admin=[secrets.token_hex(32) for _ in range(3)]
    cfg=Config(url,'https://localhost/',device,admin,load_pem_public_key((root/'keys/public.pem').read_bytes()),port,0,2000,None,None,console_token=key)
    runner=web.AppRunner(public_app(Controller(cfg)),access_log=None)
    await runner.setup()
    try:
        await web.SockSite(runner,sock).start()
        async with ClientSession() as client:
            await check_api(client,url,key,device)
            await browser_checks(client,url,key,device,folder)
    finally:await runner.cleanup()

if __name__=='__main__':
    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(main(Path(sys.argv[1]) if len(sys.argv)>1 else Path(tmp)))
