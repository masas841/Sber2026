"""Export the R11 fit assembly and measure its actual STEP bounds (mm)."""
import json

import cadquery as cq
import enclosure as e
import export_assembly_parts as parts

def read(name):
    return cq.importers.importStep(str(e.OUT/'STEP'/(name+'.step')))

def size(shape):
    b=shape.BoundingBox()
    return [round(v,3) for v in (b.xlen,b.ylen,b.zlen)]

def envelope(items):
    return size(cq.Compound.makeCompound([s.val() for s in items]))

body,cover,plate=map(read,['01_body','02_monolithic_cover','03_radar_partition'])
gland,sma=parts.make_ports()
pcb,copper,header,heads=parts.make_radar_ld2450()
assy=cq.Assembly(name='LD2450_R11')
solids=[]
for name,shape,rgb in [
    ('Shell',body,(.25,.29,.34)),('MonolithicCover',cover,(.30,.36,.42)),
    ('RadarPartition',plate,(.92,.92,.88)),('Gasket',e.gasket(),(.9,.4,.05)),
    ('FrontGasket',e.front_gasket(),(.9,.4,.05)),('ClampScrews_M2x10',parts.make_cover_screws(),(.8,.8,.8)),
    ('Radar',pcb,(.02,.36,.18)),('Patches',copper,(.76,.45,.13)),
    ('Header',header,(.08,.09,.1)),('RadarScrews_M2x5',heads,(.9,.9,.9)),
    ('LM2596S_Envelope',e.dc_module(),(.04,.26,.7)),('Perfboard',e.card(),(.0,.34,.19)),
    ('KF301_Envelope',e.block(),(.1,.5,.24)),('M12_TwistedPair',gland,(.1,.1,.12)),('SMA',sma,(.82,.58,.14))]:
    assy.add(shape,name=name,color=cq.Color(*rgb))
    solids.append(shape)

name='R11_assembly'
assy.export(str(e.OUT/'STEP'/(name+'.step')))
actual=size(read(name).val())
assert envelope(solids)==actual
dc=e.dc_module().val().BoundingBox()
kf=e.block().val().BoundingBox()
gap=kf.ymin-(e.Y_BOT+e.M12_THREAD-1.8)
assert gap>=6 and dc.ymin>kf.ymax and actual==[56.,112.8,52.6]
stats=dict(variant=e.VARIANT,scope='no pole, bands, flexible cables or external antenna',
           full_step_mm=actual,body_with_lug_mm=envelope([body,cover,plate]),
           kf_straight_entry_mm=round(gap,2),dc_to_kf_mm=round(dc.ymin-kf.ymax,2),
           m12_seat_mm=round(e.NUT_Y-e.Y_BOT,2),m12_thread_mm=e.M12_THREAD,sma_seat_mm=round(e.Y_TOP-e.RF_NUT,2),
           side_head_margin_mm=round(e.BX-2.05-e.WIN_W/2,2))
print(stats,flush=True)
(e.OUT/'QA/envelope.json').write_text(json.dumps(stats,indent=2),encoding='utf-8')
