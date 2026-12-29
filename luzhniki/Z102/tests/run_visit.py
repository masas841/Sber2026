"""Run in an MSVC developer shell or with c++ in PATH. No board required."""
import shutil,subprocess,tempfile
from pathlib import Path
src=Path(__file__).resolve().parent
with tempfile.TemporaryDirectory() as temp:
    folder=Path(temp)
    for stub in ['Arduino.h','Preferences.h','freertos/FreeRTOS.h','freertos/semphr.h','freertos/queue.h','driver/gpio.h','driver/uart.h']:
        (folder/stub).parent.mkdir(exist_ok=True,parents=True)
        (folder/stub).touch()
    for test in ('dmx','triggers','radar','links','guards','ld_read','visit','status'):
        unit=str(src/('test_'+test+'.cpp'))
        exe=str(folder/(test+'.exe'))
        if shutil.which('cl'):
            args=['cl','/nologo','/EHsc','/utf-8','/std:c++17','/W3','/I'+temp,unit,'/Fe:'+exe]
        else:
            compiler=['zig','c++'] if not shutil.which('c++') and shutil.which('zig') else ['c++']
            args=[*compiler,'-std=c++17','-I'+temp,unit,'-o',exe]
        subprocess.run(args,cwd=temp,check=True)
        subprocess.run([exe],cwd=temp,check=True)
