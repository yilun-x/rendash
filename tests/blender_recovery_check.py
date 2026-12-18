"""Exercise persistent uploads via actual Blender operators in separate sessions."""
import sys
import time
import zipfile
from pathlib import Path
import bpy
import addon_utils

root,port,token,phase=sys.argv[sys.argv.index('--')+1:]
root=Path(root)
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addon'))
addon_utils.enable('rendash',default_set=True)
import rendash
bpy.ops.wm.open_mainfile(filepath=str(root/'original.blend'))
prefs=rendash.preferences()
prefs.host,prefs.port,prefs.token='127.0.0.1',int(port),token
prefs.auto_refresh=False
settings=bpy.context.window_manager.rendash
state=rendash._state


def wait(until):
    deadline=time.monotonic()+180
    while time.monotonic()<deadline:
        rendash.timer()
        if until():
            return
        time.sleep(.06)
    raise AssertionError((state['detail'],state['submission'],[(i['stage'],i['message']) for i in state['pending']]))


if phase=='submit':
    assert bpy.ops.rendash.refresh()=={'FINISHED'}
    wait(lambda:state['online'] and not state['busy'])
    import rendash.submission as workflow
    prepare=workflow.prepare_project
    def padded(blender,snapshot,archive,*args):
        prepare(blender,snapshot,archive,*args)
        with zipfile.ZipFile(archive) as z:
            project=z.read('project.blend')
            manifest=z.read('manifest.json')
        # Add an unused, declared synthetic media member, streamed without loading 350 MB into memory.
        import hashlib,json
        asset='assets/image000000/movie.mp4'
        def build(length):
            h=hashlib.sha256()
            with zipfile.ZipFile(archive,'w') as z:
                z.writestr('project.blend',project)
                with z.open(asset,'w') as f:
                    while length:
                        block=bytes(min(1024**2,length))
                        f.write(block)
                        h.update(block)
                        length-=len(block)
                m=dict(json.loads(manifest),schema=2,assets=[dict(path=asset,size=z.getinfo(asset).file_size,sha256=h.hexdigest())])
                z.writestr('manifest.json',json.dumps(m))
        build(1)
        build(351281902-archive.stat().st_size+1-8)
        assert archive.stat().st_size==351281902
    workflow.prepare_project=padded
    settings.kind='ANIMATION'
    bpy.context.scene.frame_start,bpy.context.scene.frame_end=70,105
    assert bpy.ops.rendash.submit()=={'FINISHED'}
    wait(lambda: not state['busy'] and state['pending'] and state['pending'][0]['stage']=='Waiting for network')
    d=state['pending'][0]
    assert d['offset']==331350016 and d['total']==351281902
    (root/'id').write_text(d['job_id'])
    for n in range(5):
        bpy.ops.rendash.transfer(key=d['id'],action='run')
        wait(lambda: not state['busy'] and state['pending'][0]['stage']=='Waiting for network')
elif phase=='resume':
    wait(lambda:not state['busy'] and (state['submission'] or {}).get('accepted'))
    assert state['submission']['job_id']==(root/'id').read_text()
else:
    bpy.ops.rendash.refresh()
    wait(lambda:not state['busy'])
    assert bpy.ops.rendash.more(intervals='384-426, 549-560, 759-766')=={'FINISHED'}
    wait(lambda:not state['busy'] and not state['pending'] and len(settings.jobs)==4)
    assert sum(j.total_frames for j in settings.jobs)==99
    assert len({j.output_path for j in settings.jobs})==4
print('RECOVERY_OK',phase)
