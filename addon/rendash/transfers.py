"""Durable, credential-free transfers. One attempt per timer dispatch, never sleep on the UI thread."""
import json
import os
from pathlib import Path
import random
import re
import shutil
import time
import uuid

from .client import ClientError, TransportError, file_digest


def write(path, value):
    tmp = path.with_name(uuid.uuid4().hex + ".tmp")
    with tmp.open("x", encoding="utf8") as f:
        json.dump(value, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def acquire(folder):
    f = (folder / "lock").open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            if not f.tell():
                f.write(b"0")
                f.flush()
            f.seek(0)
            msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(f.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        return f
    except OSError:
        f.close()
        return None


def ranges(text, step=1):
    result = []
    for group in text.replace("–","-").split(","):
        match = re.fullmatch(r"\s*(-?\d+)\s*(?:-\s*(-?\d+))?\s*(?::\s*(\d+))?\s*", group)
        if not match:
            raise ClientError("Use ranges such as 1-11:2, 20-30 or -5--1.")
        a,b,c = int(match[1]),int(match[2] or match[1]),int(match[3] or step)
        if not -1048574 <= a <= b <= 1048574 or not 1 <= c <= 1048574 or len(range(a,b+1,c))>100000:
            raise ClientError("Check frame order, step and the 100,000-frame limit per range.")
        result.append(dict(kind="ANIMATION", frame=a, frame_start=a, frame_end=b, frame_step=c))
    if len(result)>100:
        raise ClientError("Submit up to 100 ranges at a time.")
    return result


class Transfer:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.path = self.folder / "transfer.json"
        self.intent = self.folder / "control.json"

    @classmethod
    def new(cls, root, client, health, kind, **details):
        task = cls(Path(root) / uuid.uuid4().hex)
        task.folder.mkdir(mode=0o700, parents=True)
        try:
            if kind == "upload":
                archive = Path(details.pop("archive"))
                size = archive.stat().st_size
                dest = task.folder / "project.zip"
                os.replace(archive,dest)
                details.update(package=str(dest),total=size,sha256=file_digest(dest))
            if kind == "download":
                path = Path(details["output"])
                if not path.parent.is_dir():
                    if os.name=="nt" or path.parts[:2]==("/","Volumes"):
                        raise ClientError("Reconnect the original download drive and choose an existing Download Folder.")
                    path.parent.mkdir(parents=True,exist_ok=True)
                if path.parent.resolve()!=path.parent or path.is_symlink():
                    raise ClientError("Choose a download folder without links.")
                details["device"] = path.parent.stat().st_dev
                path.mkdir(exist_ok=True)
                write(task.folder/"files.json",details.pop("files"))
            write(task.intent,{"action":"run","generation":0})
            write(task.path,dict(id=task.folder.name,host=client.host,port=client.port,node=health["node_id"],
                kind=kind,stage="Ready",offset=0,attempts=0,retry=0,created=time.time(),updated=time.time(),
                message="",generation=0,**details))
            return task
        except Exception:
            shutil.rmtree(task.folder,ignore_errors=True)
            raise

    def state(self):
        d = read(self.path)
        intent = read(self.intent)
        d["action"] = intent["action"]
        if intent["generation"] != d["generation"]:
            d.update(stage="Ready",retry=0,message="")
        if d["action"]=="pause":
            d["stage"]="Paused"
        return d

    def control(self, action):
        previous = read(self.intent)
        if previous["action"]=="cancel" and action!="cancel":
            raise ClientError("Cancellation is pending. Reconnect to the original node.")
        write(self.intent,dict(action=action,generation=previous["generation"]+1))

    @staticmethod
    def pending(root):
        result=[]
        for path in Path(root).glob("*/transfer.json"):
            if not re.fullmatch("[0-9a-f]{32}",path.parent.name) or path.parent.is_symlink():
                continue
            try:
                result.append(Transfer(path.parent).state())
            except FileNotFoundError:
                continue
        return sorted(result,key=lambda d:d["created"])

    def run(self, client, notify, stopped):
        try:
            lock = acquire(self.folder)
        except FileNotFoundError:
            return None
        if lock is None:
            return None
        with lock:
            if not self.path.exists():
                return None
            d = self.state()
            intent = read(self.intent)
            if intent["action"]=="pause":
                return None
            d.update(generation=intent["generation"], action=intent["action"])
            client.managed = True

            def save(**changes):
                d.update(changes,updated=time.time())
                write(self.path,d)
                notify(dict(d))

            def interrupted():
                return stopped() or read(self.intent)!=intent

            def check():
                if interrupted():
                    raise ClientError("Transfer interrupted.")

            try:
                save(stage="Connecting",message="",retry=0)
                if [client.host,client.port] != [d["host"],d["port"]]:
                    raise ClientError("Reconnect to the original node address.")
                if d["action"]=="cancel" and not d.get("job_id") and not d.get("creating"):
                    result={"cancelled":True}
                elif d["kind"]=="download" and d["action"]=="cancel":
                    self.cancel_files(d)
                    result = {"cancelled": True}
                else:
                    health=client.request("GET","health")
                    if d["node"] != health.get("node_id") or not d["node"]:
                        raise ClientError("Node identity changed. Reconnect to the original render PC.")
                    check()
                    if d["kind"]=="download":
                        result=self.download(client,d,save,interrupted)
                    else:
                        result=self.submit(client,health,d,save,interrupted,check)
                if interrupted() and d["action"]!="cancel":
                    return None
            except Exception as exc:
                if interrupted():
                    return None
                if isinstance(exc,TransportError):
                    n=d["attempts"]
                    delay=min(60,(1,2,5,10,20,40,60)[min(n,6)] + random.uniform(0,.7))
                    save(stage="Waiting for network",attempts=n+1,retry=time.time()+delay,message=str(exc))
                else:
                    message=str(exc)
                    if isinstance(exc,OSError):
                        message="Check disk space, folder access and the original drive. " + message
                    save(stage="Needs attention",message=message)
                return None
            self.path.unlink()
        shutil.rmtree(self.folder,ignore_errors=True)
        return result

    def submit(self,c,health,d,save,interrupted,check):
        key=d.get("job_id")
        if d["action"]=="cancel":
            if not key and d.get("creating"):
                reply=c.request("POST","requests/"+d["id"]+"/cancel",{})
            elif key:
                c.validate_job_id(key)
                reply=c.request("POST","jobs/"+key+"/cancel",{})
            else:
                return {"cancelled":True}
            if reply["status"] not in {"Completed","Failed","Cancelled"}:
                raise TransportError("Waiting for cancellation.")
            return {"cancelled":True}
        if "request_id" not in health.get("capabilities",[]):
            raise ClientError("Restore the updated node to continue safely.")
        if not key:
            save(stage="Creating task",creating=True)
            check()
            job=c.request("POST","jobs",self.body(d))
            key=job["id"]
            c.validate_job_id(key)
            save(job_id=key,attempts=0)
        c.validate_job_id(key)
        route="jobs/"+key
        job=c.request("GET",route)
        if job.get("id")!=key or job.get("request_id")!=d["id"]:
            raise ClientError("Job identity mismatch. Check the node and original job.")
        if d["kind"]=="upload" and (job.get("package_sha256")!=d["sha256"] or job.get("package_size")!=d["total"]):
            raise ClientError("Project identity mismatch. Cancel and submit a fresh copy.")
        if job["status"]=="Cancelled":
            return {"cancelled":True}
        if job["committed"]:
            return job
        if job["status"]=="Failed":
            raise ClientError(job["error"])
        if not job["uploaded"]:
            path=self.folder/"project.zip"
            if d["kind"]!="upload" or not path.is_file() or path.is_symlink() or path.stat().st_size!=d["total"]:
                raise ClientError("Local package missing or damaged. Restore the package or cancel and submit again.")
            save(stage="Checking project")
            if file_digest(path,interrupted)!=d["sha256"]:
                raise ClientError("Local package changed. Cancel and submit the project again.")
            def update(value):
                if value["stage"]=="UPLOADING":
                    pos=value["bytes_done"]
                    save(stage="Uploading",offset=pos,attempts=0 if pos>d["offset"] else d["attempts"],
                         rate=value.get("rate",0),remaining=value.get("remaining"))
                else:
                    save(stage="Verifying upload")
            if job.get("upload_offset",0)<d["offset"]:
                raise ClientError("The node lost confirmed data. Cancel and submit again.")
            job=c._upload_chunks(key,path,d["total"],d["sha256"],health["upload_chunk_bytes"],
                                 lambda *_:None,interrupted,update)
        if not job["uploaded"]:
            raise ClientError("Upload not verified. Check the node.")
        check()
        save(stage="Confirming submission")
        reply=c.request("POST",route+"/commit",{})
        if reply.get("id")!=key or not reply.get("committed"):
            raise ClientError("Commit not confirmed. Retry to check this job.")
        return reply

    @staticmethod
    def body(d):
        body=dict(d["options"],request_id=d["id"])
        if d["kind"]=="upload":
            body.update(package_sha256=d["sha256"],package_size=d["total"])
        return body

    def destination(self,d):
        folder=Path(d["output"])
        if (not folder.is_dir() or folder.resolve()!=folder or folder.stat().st_dev!=d["device"]
                or folder.parent.stat().st_dev!=d["device"]):
            raise ClientError("Reconnect the original download drive and click Retry now.")
        return folder

    def cancel_files(self,d):
        folder=self.destination(d)
        for item in read(self.folder/"files.json"):
            part=folder/("." + item["name"]+"."+item["sha256"]+".part")
            if part.parent==folder and re.fullmatch(r"\.frame_-?\d+\.[a-zA-Z0-9]+\.[0-9a-f]{64}\.part",part.name):
                part.unlink(missing_ok=True)

    def download(self,c,d,save,interrupted):
        items=read(self.folder/"files.json")
        route="jobs/"+d["job_id"]+"/files"
        current={i["name"]:i for i in c.request("GET",route)["files"]}
        if any(current.get(i["name"])!=i for i in items):
            raise ClientError("Remote files changed. Cancel, verify frames and refresh View Results.")
        completed=d.get("verified",0)
        for n,item in enumerate(items):
            if interrupted():
                raise ClientError("Download paused.")
            folder=self.destination(d)
            if not re.fullmatch(r"frame_-?[0-9]+\.[A-Za-z0-9]{1,10}",item["name"]):
                raise ClientError("Invalid output filename.")
            if n < completed:
                dest=folder/item["name"]
                if (dest.parent==folder and not dest.is_symlink() and dest.is_file()
                        and dest.stat().st_size==item["size"] and file_digest(dest,interrupted)==item["sha256"]):
                    path=str(dest)
                    continue
            def progress(done,total):
                save(stage="Downloading",verified=n,file_size=total,offset=done,
                     attempts=0 if done>d.get("offset",0) else d["attempts"])
            path=c.fetch(d["job_id"],item,folder/item["name"],interrupted,progress)
            save(stage="Downloading",verified=n+1,offset=0,attempts=0 if n+1>d.get("verified",0) else d["attempts"])
        return {"downloaded":path if len(items)==1 else str(folder), "preview":d.get("preview",False),"count":len(items)}
