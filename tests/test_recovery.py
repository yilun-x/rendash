"""Loopback only. Use isolated storage and simulated interruptions, never a production job."""
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import tempfile
import threading
import unittest
import zipfile
from unittest.mock import patch

from rendash_node.api import Server
from rendash_node.config import Config
from rendash_node.jobs import JobStore, JobError, CHUNK_BYTES
from test_feedback import workflow
from rendash_protocol.client import Client, TransportError, ClientError
from test_node import package


def fixture(path, size=351281902):
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as z:
        z.writestr("manifest.json", '{"schema":1}')
        overhead = z.fp.tell() + 30 + len('project.blend') + 2*46 + len('project.blendmanifest.json') + 22
        with z.open("project.blend", "w") as f:
            f.write(b"BLENDER-v503")
            left = size - overhead - 12
            while left:
                n = min(CHUNK_BYTES, left)
                f.write(bytes(n))
                left -= n
    assert path.stat().st_size == size


class Recovery(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.config = Config("unused", str(self.root/"node"), secrets.token_hex(32), port=0)
        self.start()
        self.addCleanup(self.stop)

    def start(self):
        self.store = JobStore(self.config)
        self.server = Server(self.config, self.store)
        self.config.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval":.02})
        self.thread.start()
        self.client = Client(self.config.host, self.config.port, self.config.token)

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.store.stop()

    def test_01_resume_bytes(self):
        path = self.root / "project.zip"
        fixture(path)
        job = self.store.create({"name":"Synthetic", "output_location":"default"})
        key = job["id"]
        receive = self.store.receive_chunk
        drops = []
        def fail(key, stream, size, offset, *args):
            if offset >= 79 * CHUNK_BYTES:
                drops.append(offset)
                raise ConnectionResetError("test outage")
            return receive(key, stream, size, offset, *args)
        with patch.object(self.store, "receive_chunk", fail), patch("time.sleep"), self.assertRaises(TransportError):
            self.client.upload(key, path, chunk_size=CHUNK_BYTES)
        self.assertEqual(self.store.get(key)["upload_offset"], 331350016)
        print("Interrupted after",self.store.get(key)["upload_offset"],"bytes. Failed requests",len(drops))
        self.stop()
        self.start()
        sent = []
        receive = self.store.receive_chunk
        def count(key, stream, size, offset, *args):
            sent.append(size)
            return receive(key, stream, size, offset, *args)
        with patch.object(self.store, "receive_chunk", count):
            result = self.client.upload(key, path, chunk_size=CHUNK_BYTES)
        print("Resume bytes",sum(sent),"requests",len(sent))
        self.assertEqual((sum(sent), len(sent)), (19931886, 5))
        self.assertEqual(result["output_path"],job["output_path"])
        self.assertTrue(result["uploaded"])
        self.assertEqual(len(self.store.list()),1)

    def test_03_idempotent_create(self):
        opts = {"request_id":secrets.token_hex(16),"output_location":"default"}
        first = self.store.create(opts)
        self.assertEqual(first['id'],self.store.create(opts)['id'])
        with self.assertRaises(JobError):
            self.store.create(dict(opts,frame=3))
        self.assertEqual(len(list(Path(first["output_path"]).parent.glob("Render *"))),1)

    def task(self, blob=None):
        from rendash_protocol.transfers import Transfer
        path=self.root/'local.zip'
        path.write_bytes(blob or package())
        return Transfer.new(self.root/'queue',self.client,self.client.request('GET','health'),
                            'upload',archive=path,options={'name':'Fixture','output_location':'default'})

    def attempt(self,task):
        return task.run(self.client, lambda _:None, lambda:False)

    def test_02_restart_preserves_intent_and_rejects_changed_package(self):
        from rendash_protocol.transfers import Transfer
        for mode in ('changed','missing','wrongnode'):
            task=self.task()
            with patch.object(self.client,'_upload_chunks',side_effect=TransportError('offline')):
                self.attempt(task)
            self.assertNotIn(self.config.token,task.path.read_text())
            self.stop()
            self.start()
            task=Transfer(task.folder)
            path=task.folder/'project.zip'
            if mode=='changed':
                path.write_bytes(bytes(path.stat().st_size))
            elif mode=='missing':
                path.unlink()
            else:
                self.store.node_id=secrets.token_hex(16)
            self.attempt(task)
            self.assertEqual(task.state()['stage'],'Needs attention')
            self.assertFalse(self.store.get(task.state()['job_id'])['uploaded'])

    def test_03_drop_all_responses(self):
        task=self.task()
        counts=[]
        for method in ('create','receive_chunk','finish_chunks','commit'):
            original=getattr(self.store,method)
            def drop(*args):
                original(*args)
                counts.append(method)
                raise ConnectionResetError('dropped response')
            with patch.object(self.store,method,drop):
                self.assertIsNone(self.attempt(task))
            self.assertEqual(task.state()['stage'],'Waiting for network',task.state()['message'])
            self.assertEqual(len(self.store.list()),1)
        job=self.attempt(task)
        self.assertEqual(job['status'],'Queued')
        self.assertEqual(len(counts),4)
        self.assertEqual(len(list((self.root/'node/Renders').glob("Render *"))),1)
        self.assertFalse(task.folder.exists())

    def test_04_four_ranges_no_extra_bytes_and_changed_resource(self):
        from rendash_protocol.transfers import ranges,Transfer
        def media(content):
            path='assets/image000000/frame0001.png'
            manifest={'schema':2,'assets':[dict(path=path,size=len(content),sha256=hashlib.sha256(content).hexdigest())]}
            return package(members=[('project.blend',b'BLENDER-v503demo'),('manifest.json',json.dumps(manifest)),(path,content)])
        sections=ranges('70-105,384-426,549-560,759-766')
        archive=self.root/'first.zip'
        archive.write_bytes(media(b'one'))
        size=archive.stat().st_size
        health=self.client.request('GET','health')
        parent=self.root/'queue'
        with patch.object(self.store,'receive_chunk',wraps=self.store.receive_chunk) as receive:
            job=self.attempt(Transfer.new(parent,self.client,health,'upload',archive=archive,
                            options=dict(sections[0],output_location='default')))
            self.store.unpack(job['id'])
            origin=self.store.get(job['id'])
            jobs=[origin]
            for section in sections[1:]:
                task=Transfer.new(parent,self.client,health,'reuse',options=dict(section,output_location='default',snapshot_id=origin['snapshot_id']))
                jobs.append(self.attempt(task))
            self.assertEqual(sum(j["total_frames"] for j in jobs),99)
            self.assertEqual(len(set(j['output_path'] for j in jobs)),4)
            self.assertEqual([x.args[2] for x in receive.call_args_list],[size])
            print('Ranges: 99 frames, bytes:',size,0,0,0)
        altered=self.attempt(self.task(media(b'two')))
        self.store.unpack(altered['id'])
        self.assertNotEqual(origin['content_sha256'], self.store.get(altered['id'])['content_sha256'])
        with self.assertRaises(JobError):
            self.store.evict(origin["snapshot_id"])
        for j in jobs:
            self.store.cancel(j['id'])
        self.store.evict(origin["snapshot_id"])
        with self.assertRaises(JobError):
            self.store.create(dict(snapshot_id=origin['snapshot_id']))

    def test_07_pause_cancel_offline_and_lock(self):
        from rendash_protocol.transfers import Transfer,acquire
        task=self.task()
        with acquire(task.folder):
            self.assertIsNone(self.attempt(task))
        with patch.object(self.client,'_upload_chunks',side_effect=TransportError('offline')):
            self.attempt(task)
        key=task.state()['job_id']
        task.control("pause")
        self.assertIsNone(self.attempt(Transfer(task.folder)))
        self.assertEqual(task.state()['stage'],"Paused")
        paused = Transfer(task.folder)
        paused.control("run")
        self.assertEqual(self.attempt(paused)["id"], key)
        self.assertTrue(self.store.get(key)["committed"])
        task=self.task()
        with patch.object(self.client,'_upload_chunks',side_effect=TransportError('offline')):
            self.attempt(task)
        key=task.state()['job_id']
        task.control("cancel")
        with patch.object(self.client,'request',side_effect=TransportError('offline')):
            for _ in range(9):
                self.attempt(task)
        self.assertEqual(task.state()['action'],"cancel")
        self.assertEqual(task.state()['attempts'],10)
        self.assertTrue(self.attempt(Transfer(task.folder))['cancelled'])
        self.assertEqual(self.store.get(key)['status'],"Cancelled")
        self.stop()
        self.start()
        self.assertEqual(self.store.get(key)['status'],"Cancelled")
        self.assertFalse(task.folder.exists())

    def test_08_bad_credentials_and_storage(self):
        task=self.task()
        self.client.token=secrets.token_hex(32)
        self.attempt(task)
        self.assertIn("pair again",task.state()['message'])
        self.client.token=self.config.token
        with patch('rendash_node.jobs.shutil.disk_usage') as disk:
            disk.return_value.free=0
            self.attempt(task)
        self.assertEqual(task.state()['stage'],'Needs attention')
        self.assertIn('space',task.state()['message'])

    def test_09_download_resume_12_files(self):
        from rendash_protocol.transfers import Transfer
        from rendash_node.api import Handler
        key=self.store.create({})['id']
        folder=self.store.directory(key)/'output'
        for i in range(1,13):
            (folder/('frame_%06d.png'%i)).write_bytes(bytes([i])*(2*1024**2 if i==9 else 256))
        self.store.update(key,status='Completed')
        files=self.store.files(key)
        task=Transfer.new(self.root/'queue',self.client,self.client.request('GET','health'),'download',
                          output=str(self.root/'out'),job_id=key,files=files,count=12)
        stream=Handler.stream
        sent=[]
        def cut(handler,f,size,ctype,etag):
            sent.append((Path(f.name).stem,handler.headers.get('Range')))
            if len(sent)==9:
                handler.send_response(200)
                handler.send_header('Content-Length',str(size))
                handler.send_header('ETag',etag)
                handler.end_headers()
                handler.wfile.write(f.read(size//2))
                return
            return stream(handler,f,size,ctype,etag)
        with patch.object(Handler,'stream',cut):
            self.assertIsNone(self.attempt(task))
            self.assertEqual(task.state()['verified'],8)
            self.assertEqual(task.state()['offset'],1048576)
            self.stop()
            self.start()
            self.assertEqual(self.attempt(Transfer(task.folder))['count'],12)
        self.assertEqual(sent[9],('frame_000009','bytes=1048576-'))
        self.assertEqual(len(sent),13)
        for path in folder.iterdir():
            self.assertEqual(path.read_bytes(),(self.root/'out'/path.name).read_bytes())
        print('Download resumed at',sent[9], 'verified 12/12')

    def test_09_replaced_remote_never_appended(self):
        from rendash_protocol.transfers import Transfer
        key=self.store.create({})['id']
        folder=self.store.directory(key)/'output'
        path=folder/'frame_000001.png'
        path.write_bytes(b'original')
        self.store.update(key,status='Completed')
        item=self.store.files(key)[0]
        out=self.root/'out'
        task=Transfer.new(self.root/'queue',self.client,self.client.request('GET','health'),'download',
                          output=str(out),job_id=key,files=[item],count=1)
        part=out/('.'+path.name+'.'+item['sha256']+'.part')
        part.write_bytes(b'orig')
        path.write_bytes(b'replaced')
        self.assertIsNone(self.attempt(task))
        self.assertEqual(task.state()['stage'],'Needs attention')
        self.assertEqual(part.read_bytes(),b'orig')
        self.assertFalse((out/path.name).exists())
        task.control('cancel')
        self.attempt(task)
        self.assertFalse(part.exists())

    def test_02_partial_not_checkpoint(self):
        task=self.task()
        blob=(task.folder/"project.zip").read_bytes()
        sha=hashlib.sha256(blob).hexdigest()
        key=self.store.create({})["id"]
        self.store.receive_chunk(key,io.BytesIO(blob),len(blob),0,len(blob),sha,sha)
        part=self.store.directory(key)/"chunks.part"
        with part.open("ab") as out:
            out.write(b"unconfirmed")
        self.stop()
        self.start()
        self.assertEqual(part.read_bytes(),blob)
        part.write_bytes(blob[:-1])
        self.stop()
        self.start()
        self.assertIn("incomplete",self.store.get(key)["error"])
        with self.assertRaises(JobError):
            self.store.commit(key)

    def test_07_cancel_before_create_and_after_ambiguous_create(self):
        for lost in [False,True]:
            task=self.task()
            rid=task.state()['id']
            original=self.store.create
            def disconnected(body):
                if lost:
                    original(body)
                raise ConnectionResetError()
            with patch.object(self.store,'create',disconnected):
                self.attempt(task)
            self.assertTrue(task.state()['creating'])
            task.control('cancel')
            self.assertTrue(self.attempt(task)['cancelled'])
            if lost:
                self.assertEqual(self.store.list()[0]['status'],'Cancelled')
            else:
                self.assertEqual(len(self.store.list()),0)
                with self.assertRaises(JobError):
                    self.store.create({'request_id':rid})

    def test_08_repeated_crash_and_unavailable_output(self):
        import time
        from rendash_node.config import atomic_json
        task=self.task()
        key=self.attempt(task)['id']
        self.store.unpack(key)
        self.store.update(key,status="Rendering",attempt_frame=1)
        atomic_json(self.store.directory(key)/'attempt.json',{'frame':1})
        for i in range(3):
            self.store.update(key,status="Rendering")
            self.stop()
            self.start()
        self.store.start()
        end=time.monotonic()+5
        while self.store.get(key)['status']!='Failed' and time.monotonic()<end:
            time.sleep(.05)
        self.assertIn("Repeated interruption",self.store.get(key)['error'])
        output=Path(self.store.get(key)['output_path'])
        output.rename(output.parent/'offline')
        with self.assertRaisesRegex(ClientError,'Reconnect'):
            self.client.request('POST','jobs/'+key+'/repair',{})
        self.assertFalse(output.exists())

    def test_10_old_config_and_legacy_history(self):
        from dataclasses import asdict
        data=asdict(self.config)
        data.pop('max_cache_bytes')
        file=self.root/'config.json'
        file.write_text(json.dumps(data))
        settings=Config.load(file,validate=False)
        settings.save(file)
        self.assertEqual(json.loads(file.read_text()),json.loads(json.dumps(data)))
        job=self.store.create({})
        directory=self.store.directory(job['id'])
        job.pop('recovery_version')
        job.update(status='Completed',committed=True)
        (directory/'job.json').write_text(json.dumps(job))
        self.stop()
        self.start()
        self.assertEqual(self.store.get(job['id'])['status'],'Completed')
        with self.assertRaises(JobError):
            self.store.repair(job['id'],True)

    def test_11_cache_and_verify_api(self):
        from rendash_node.scripts.integrity import exclusive
        key=self.attempt(self.task())['id']
        self.store.unpack(key)
        self.store.update(key,status="Completed")
        api=self.client.request
        entry=api("GET","snapshots")["snapshots"][0]
        self.assertFalse(entry["in_use"])
        self.assertEqual(api('POST','jobs/'+key+'/verify-frames',{})['missing_frames'],[1])
        with exclusive(self.store.root/'renderer.lock'):
            with self.assertRaises(ClientError):
                api('POST','snapshots/'+entry["id"]+'/remove',{})
        with patch.object(self.store,"scan",wraps=self.store.scan):
            result=api('POST','jobs/'+key+'/repair',{})
            self.assertEqual(result['status'],'Queued')
            with self.assertRaises(ClientError):
                api('POST','jobs/'+key+'/repair',{})
            with self.assertRaises(ClientError):
                api('POST','snapshots/'+entry['id']+'/remove',{})
        self.store.cancel(key)
        api('POST','snapshots/'+entry['id']+'/remove',{})
        self.assertEqual(api("GET","snapshots")["snapshots"],[])
        self.assertTrue(Path(result['output_path']).is_dir())

    def test_09_wrong_range_full_body_and_drive_missing(self):
        from rendash_protocol.transfers import Transfer
        from rendash_node.api import Handler
        key=self.store.create({})['id']
        src=self.store.directory(key)/'output'/'frame_000001.png'
        src.write_bytes(b"abcdefgh")
        self.store.update(key,status="Completed")
        item=self.store.files(key)[0]
        dest=self.root/'external'/'job'
        task=Transfer.new(self.root/'queue',self.client,self.client.request('GET','health'),'download',
                          output=str(dest),job_id=key,files=[item],count=1)
        part=dest/('.'+src.name+'.'+item['sha256']+'.part')
        part.write_bytes(b"abcd")
        for code in [200,206,416]:
            def ignore_range(handler,f,size,ctype,etag):
                handler.send_response(code)
                handler.send_header("ETag",etag)
                handler.send_header("Content-Range","bytes 1-4/8")
                handler.send_header("Content-Length","4")
                handler.end_headers()
                handler.wfile.write(b"bcde")
            with patch.object(Handler,"stream",ignore_range):
                self.assertIsNone(self.attempt(task))
            self.assertEqual(task.state()['stage'],'Needs attention')
            self.assertEqual(part.read_bytes(),b'abcd')
        dest.parent.rename(self.root/'disconnected')
        self.attempt(task)
        self.assertIn("Reconnect",task.state()["message"])
        self.assertFalse(dest.parent.exists())

    def test_no_unknown_file_overwrite(self):
        from rendash_node.scripts.integrity import publish
        j=self.store.create({"output_location":"default"})
        output=Path(j['output_path'])
        path=output/'frame_000001.jpg'
        path.write_bytes(b"original")
        other=output/'.rendash-writing-pending.jpg'
        other.write_bytes(b"test")
        with self.assertRaisesRegex(ValueError,'unrecognized'):
            publish(self.store.directory(j['id']),output,j,1,other,path,'JPEG',(1,1))
        self.assertEqual(path.read_bytes(),b'original')

    def test_05_complete_valid_set_needs_no_worker(self):
        import struct,zlib,time
        from rendash_node.scripts.integrity import publish,png_size
        def chunk(tag,data):
            return struct.pack('>I',len(data))+tag+data+struct.pack('>I',zlib.crc32(tag+data))
        png=(b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',1,1,8,2,0,0,0))+
             chunk(b'IDAT',zlib.compress(bytes(4)))+chunk(b'IEND',b''))
        key=self.attempt(self.task())['id']
        self.store.unpack(key)
        job=self.store.get(key)
        directory=self.store.directory(key)
        output=Path(job['output_path'])
        pending=output/'.pending.png'
        final=output/'frame_000001.png'
        pending.write_bytes(png)
        publish(directory,output,job,1,pending,final,'PNG',(1,1))
        before=final.stat().st_mtime_ns
        self.store.update(key,status="Rendering",receipts=True)
        self.stop()
        self.start()
        with patch.object(self.store,"render") as render:
            self.store.start()
            end=time.monotonic()+5
            while self.store.get(key)['status']!='Completed' and time.monotonic()<end:
                time.sleep(.03)
            self.assertEqual(self.store.get(key)['status'],'Completed')
            render.assert_not_called()
        self.assertEqual(final.stat().st_mtime_ns,before)
        final.write_bytes(png[:-2]+b'xx')
        with self.assertRaisesRegex(ValueError,'checksum'):
            png_size(final)
        self.assertEqual(self.store.repair(key)['missing_frames'],[1])
        (output/'.rendash-job').write_bytes(b'0'*32)
        with self.assertRaisesRegex(ClientError,'different render'):
            self.client.request('POST','jobs/'+key+'/repair',{})
        self.assertTrue(final.exists())

    def test_08_cache_budget_and_changed_project(self):
        task=self.task()
        key=self.attempt(task)['id']
        self.config.max_cache_bytes=1
        with self.assertRaisesRegex(JobError,'cache full'):
            self.store.unpack(key)
        self.config.max_cache_bytes=1024**3
        self.store.unpack(key)
        (self.store.directory(key)/'project.blend').write_bytes(b'changed')
        with self.assertRaisesRegex(JobError,'changed'):
            self.store.unpack(key)

    def test_11_concurrent_requests_and_cache(self):
        from concurrent.futures import ThreadPoolExecutor
        options=dict(request_id=secrets.token_hex(16), output_location='default')
        with ThreadPoolExecutor(max_workers=8) as pool:
            ids=list(pool.map(lambda _:self.store.create(options)['id'],range(12)))
        self.assertEqual(len(set(ids)),1)
        key=self.attempt(self.task())['id']
        self.store.unpack(key)
        self.store.update(key,status="Completed")
        sid=self.store.get(key)['snapshot_id']
        barrier=threading.Barrier(2)
        def race(action):
            barrier.wait()
            try:
                action()
                return True
            except JobError:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(race,[lambda:self.store.create({'snapshot_id':sid}),lambda:self.store.evict(sid)]))
        self.assertEqual(sum(results),1)
