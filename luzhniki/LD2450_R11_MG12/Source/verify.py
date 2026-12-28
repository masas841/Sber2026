"""Check R11 STEP solids, fitting envelopes, access and ideal RF sector, in mm."""
from itertools import combinations
import json
import math

import cadquery as cq
import enclosure as e
import export_assembly_parts as parts

def read(name):
    return cq.importers.importStep(str(e.OUT/'STEP'/(name+'.step')))

checks = {}
def check(name, a, b):
    volume = e.overlap(a,b)
    checks[name] = round(volume,8)
    if volume>1e-5:
        print('INTERFERENCE',name,volume,flush=True)

base,pod,plate = map(read, ('01_body','02_monolithic_cover','03_radar_partition'))
gland,sma = parts.make_ports()
pcb,patches,hdr,heads = parts.make_radar_ld2450()
objects = dict(shell=base,pod=pod,plate=plate,seal=e.gasket(),front_seal=e.front_gasket(),patches=patches,radar_screws=heads,radar=pcb,
               header=hdr,dc=e.dc_module(),card=e.card(),kf=e.block(),
               gland=gland,sma=sma,pole=e.pole_cylinder(40.))
for a,b in combinations(objects,2):
    check(a+'_'+b,objects[a],objects[b])
for i,y in enumerate(e.STRAP_YS):
    check('strap_'+str(i),base,e.rr(56,12,0,-19.5,-18.3,0,y))
for i,(x,y) in enumerate(e.BOLTS):
    driver=e.cy(x,y,1.85,e.COVER_TOP+.01,35.)
    check(f'driver_{i}',driver,pod)
    check(f'driver_carrier_{i}',driver,plate)
    check(f'gasket_{i}',e.cy(x,y,1.,1.5,6.),objects['seal'])
    for k in ['gland','sma']:
        check(f'pilot_{k}_{i}',e.cy(x,y,1.,e.LEVEL-5,e.LEVEL),objects[k])
bolts=parts.make_cover_screws()
for tag,shape in objects.items():
    if tag!='shell':  # thread engagement in tapped pilots is intentional
        check('m2_clamp_'+tag,bolts,shape)
tip=bolts.val().BoundingBox().zmin
assert .7 < tip-(e.LEVEL-5.) < 1.2 and e.LEVEL-tip>=4.
for i,(x,y) in enumerate(e.BOLTS):
    check(f'pilot_axis_{i}',base,e.cy(x,y,.82,tip,e.LEVEL+.01))
    check(f'plate_bore_{i}',plate,e.cy(x,y,1.05,e.LEVEL-.1,e.PLATE_TOP+.1))
# The whole populated carrier moves straight through the rear of the cup.
# Check continuous swept envelopes, not just the final position.
check('board_insertion',pod,e.rr(21.,50.,.5,-20.,e.RADAR_Z+1.6))
check('plate_insertion',pod,e.rr(56.,80.,3.5,-20.,e.PLATE_TOP))
for i,(x,y,r) in enumerate(e.FEEDS):
    check(f'potting_entry_{i}',pod,e.cy(x,y,r,-20.,e.PLATE_TOP+1))
    check(f'potting_land_{i}',e.front_gasket(),e.cy(x,y,r+.35,e.PLATE_TOP,e.PLATE_TOP+1))
for k in (-1,1):
    driver=e.cy(k*6.76,k*21.26,1.8,e.RADAR_Z+1.4,35.)
    for tag in ('plate','patches','header','radar'):
        check(f'pcb_driver_{k}_{tag}',driver,objects[tag])
# Uniform active face must be solid over the entire aperture, not just at centre.
face=e.rr(e.POD_W,e.POD_H,1.4,e.H,e.H+e.WINDOW_T)
assert abs(e.overlap(face,pod)-face.val().Volume())<1e-4
assert len(pod.solids().vals())==1 and pod.val().isValid()
assert len(e.BOLTS)==9 and abs(e.H-e.RADAR_Z-6.2)<1e-6
# Straight entry only. No assumption about bend radius or complete harness.
mouth=e.TB_PIN_Y-e.KF_L/2
for i in range(4):
    x=e.TB_X+(i-1.5)*5.08
    for tag in ['shell','dc','seal','gland','sma']:
        check(f'kf_driver_{i}_{tag}',objects[tag],e.cy(x,e.TB_PIN_Y+.3,1.85,1.6,30.))
        check(f'kf_inlet_{i}_{tag}',objects[tag],e.along_y(x,mouth-6.,mouth,-5.,.9))
for tag in ['shell','seal','kf']:
    check('trimmer_'+tag,objects[tag],e.cy(e.DC_X-6.5,e.DC_Y+7.2,1.8,1.,30.))
for i,(x,y,r) in enumerate(e.FEEDS):
    path=e.cy(x,y,r-.05,-7.,e.RADAR_Z-e.PCB_T-.2)
    for tag in ['shell','pod','plate','front_seal','dc','card','kf','header']:
        check(f'feed_{i}_{tag}',path,objects[tag])
depth=6.5
w=15+2*depth*math.tan(math.pi/3)
h=44+2*depth*math.tan(math.radians(35))/math.cos(math.pi/3)
beam=e.wp(0,0,e.RADAR_Z).rect(15,44).workplane(offset=6.199).rect(w,h).loft(ruled=True)
check('pod_sector',pod,beam)
check('shell_sector',base,beam)
check('under_dc',base,e.rr(17.,38.,0,e.FLOOR+.1,e.DC_Z0,e.DC_X,e.DC_Y))
check('under_kf',base,e.rr(17.,9.,0,e.FLOOR+.1,e.TB_Z1,e.TB_X,e.TB_Y))
# Insertion and seating of both captive nuts before the boards are fitted.
# Swept 18.04 AF hex, translated straight down with flats horizontal.
r=18.04/math.sqrt(3)
drop=cq.Workplane('XZ',origin=(0,e.Y_SVC_BOT+4.25,e.SZ)).polyline([
    (-r,25),(-r,0),(-r/2,-9.02),(r/2,-9.02),(r,0),(r,25)]).close().extrude(3.90)
check('m12_drop',base,drop)
# ZETA zeta35227 factory STEP. Separate the captive nut from the nominal
# 2.23 mm mounting gap to simulate 2.30 mm wall with no washer compression.
mg=cq.importers.importStep(str(e.OUT/'QA'/'MG12.stp')).translate((9.00963249439837,-19.5930944949803,.820961484608006))
mg=mg.rotate((0,0,0),(1,0,0),180).rotate((0,0,0),(0,1,0),math.degrees(math.asin(.06768742788))-30)
nut=mg.intersect(e.rr(30,10,0,-13,13,0,4))
outside=mg.intersect(e.rr(30,30,0,-13,13,0,-16))
assert nut.val().BoundingBox().xlen>18 and nut.val().BoundingBox().zlen<18.01
for label,obj in [('nut',nut.translate((0,e.NUT_Y,e.SZ))),('fitting',outside.translate((0,e.Y_BOT+2.23,e.SZ)))]:
    for key in ['shell','kf','card','seal','plate','pole']:
        check('zeta_'+label+'_'+key,objects[key],obj)

check('m12_slide',base,e.nut_slot(0,e.NUT_Y+.01,e.Y_SVC_BOT+4.25,18.04))
check('sma_drop',base,e.rr(9.29,2.44,0,e.RF_Z-4.02,11,e.X_RF,e.Y_SVC_TOP-1.7))
check('sma_slide',base,e.nut_slot(e.X_RF,e.Y_SVC_TOP-2.92,e.RF_NUT-.01,8.04,e.RF_Z))
for x,y in e.BOLTS:
    pilot=e.cy(x,y,1.1,e.LEVEL-5,e.LEVEL)
    check(f'm12_pilot_{x}_{y}',pilot,e.nut_slot(0,e.NUT_Y,e.Y_SVC_BOT,e.NUT_AF))
    check(f'sma_pilot_{x}_{y}',pilot,e.nut_slot(e.X_RF,e.Y_SVC_TOP-1.3,e.RF_NUT,8.4,e.RF_Z))
for tag in ['shell','pod','plate','front_seal','seal','dc','card','kf','pole','sma','gland']:
    shape=objects[tag]
    if tag!='gland':
        check('m12_rotation_'+tag,shape,e.along_y(0,e.Y_BOT-22,e.Y_BOT-.01,e.SZ,9.35))
    check('cable6_'+tag,shape,e.along_y(0,e.Y_BOT-42,e.Y_BOT+e.M12_THREAD,e.SZ,3.))
    if tag!='sma':
        check('sma_spanner_'+tag,shape,e.along_y(e.X_RF,e.Y_TOP+.01,e.Y_TOP+12,e.RF_Z,7.))
        # Conservative box around the straight pigtail and a 6 mm radius elbow.
        check('rf_run_'+tag,shape,e.along_y(e.X_RF,19.,e.RF_NUT-4.5,e.RF_Z,1.25))
        check('rf_bend_'+tag,shape,e.rr(2.5,8.5,0,e.RF_Z-1.25,1.,e.X_RF,16.))
        check('rf_feed_'+tag,shape,e.cy(e.X_RF,13.,1.25,-1.,e.RADAR_Z-e.PCB_T-.2))
print('Checks:',len(checks),'max intersection mm3:',max(checks.values()))
(e.OUT/'QA/fit.json').write_text(json.dumps(checks,indent=2))
assert max(checks.values())<1e-5
