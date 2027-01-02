"""FD-bound Telegram attachment partials and publication (Linux containers).

Do not follow symlinks, accept existing hardlinks or give Telethon a path to
reopen. The same open regular inode is resumed, hashed and atomically linked
as a final file, guarded by directory FD and visible-path identity checks.
"""
import hashlib,os,re,stat
from pathlib import Path
from app import download_queue

class PartError(ValueError):pass

def _identity(st):return st.st_dev,st.st_ino

def _signature(st):return download_queue._signature(st)

def _digest(f):
    f.seek(0);h=hashlib.sha256()
    for b in iter(lambda:f.read(1024*1024),b""):h.update(b)
    return h.hexdigest()

class SecurePart:
    def __init__(self,folder,jid):
        self.folder=Path(folder);self.name=".tg-"+jid+".part"
        if not re.fullmatch(r"[0-9a-f]{24}",jid):raise PartError("下载任务 ID 无效")
        self.directory=None;self.file=None;self.verified=None
    def __enter__(self):
        try:
            self.directory=download_queue._open_directory(self.folder)
            flags=os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC
            fd=os.open(self.name,flags,0o600,dir_fd=self.directory)
            self.file=os.fdopen(fd,"r+b")
            self.check()
            return self
        except (OSError,ValueError):
            self.close();raise PartError("临时文件异常或目录已变化") from None
    def close(self):
        if self.file is not None:self.file.close();self.file=None
        if self.directory is not None:os.close(self.directory);self.directory=None
    def __exit__(self,*exc):self.close()
    def _visible(self):
        fd=download_queue._open_directory(self.folder)
        try:
            if _identity(os.fstat(fd))!=_identity(os.fstat(self.directory)):raise PartError("下载目录已变化")
        finally:os.close(fd)
    def _path(self,name):
        return os.stat(name,dir_fd=self.directory,follow_symlinks=False)
    def check(self,links=1):
        self._visible();st=os.fstat(self.file.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_nlink!=links or _signature(st)!=_signature(self._path(self.name)):
            raise PartError("临时文件身份异常")
        return st
    def verify(self):
        self.file.flush();os.fsync(self.file.fileno())
        st=self.check();sha=_digest(self.file)
        if _signature(st)!=_signature(self.check()):raise PartError("校验期间临时文件已变化")
        self.verified=_signature(st)
        return st.st_size,sha
    def _dedup(self,candidate,size,sha):
        # Existing final file is opened read-only by directory FD. A
        # symlink, hardlink or changed/fifo destination is not read/reused.
        fd=None
        try:
            st=self._path(candidate)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_size!=size:return False
            fd=os.open(candidate,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=self.directory)
            with os.fdopen(fd,"rb") as f:
                fd=None
                if _signature(os.fstat(f.fileno()))!=_signature(st) or _digest(f)!=sha:return False
                return _signature(st) if _signature(os.fstat(f.fileno()))==_signature(st)==_signature(self._path(candidate)) else False
        except (OSError,ValueError):return False
        finally:
            if fd is not None:os.close(fd)
    def publish(self,name,size,sha):
        if not name or Path(name).name!=name or name.startswith("."):raise PartError("文件名无效")
        original=self.check()
        if original.st_size!=size or self.verified!=_signature(original):raise PartError("文件校验后已变化")
        for i in range(10000):
            candidate=name if i==0 else f"{Path(name).stem} ({i}){Path(name).suffix}"
            if self.verified!=_signature(self.check()):raise PartError("文件校验后已变化")
            try:
                # With a destination dir_fd Python uses linkat with
                # AT_SYMLINK_FOLLOW on the kernel-owned /proc/self/fd
                # reference. Link the actual already-open inode, not a
                # potentially attacker-replaced .part directory entry.
                os.link("/proc/self/fd/"+str(self.file.fileno()),candidate,dst_dir_fd=self.directory,follow_symlinks=True)
            except FileExistsError:
                same=self._dedup(candidate,size,sha)
                if same and _signature(self._path(candidate))==same:
                    if self.verified!=_signature(self.check()):raise PartError("文件校验后已变化")
                    os.unlink(self.name,dir_fd=self.directory)
                    return self.folder/candidate
                continue
            except OSError:raise PartError("无法安全发布文件") from None
            try:
                st=self.check(links=2)
                if _signature(st)!=_signature(self._path(candidate)) or _identity(st)!=_identity(original) or (st.st_size,st.st_mtime_ns)!=(original.st_size,original.st_mtime_ns):
                    raise PartError("文件发布身份异常")
                os.unlink(self.name,dir_fd=self.directory)
                return self.folder/candidate
            except (OSError,ValueError):
                # Remove only a name that is still bound to this inode;
                # never remove a competing file substituted by another
                # process.
                try:
                    if _identity(self._path(candidate))==_identity(original):os.unlink(candidate,dir_fd=self.directory)
                except OSError:pass
                raise PartError("文件发布时临时文件已变化") from None
        raise PartError("重名文件过多")
