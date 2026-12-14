"""Build a RAM-only Linux guest. No shared directories or public route."""
import gzip, stat, tarfile, os
from pathlib import Path
home=Path(os.environ.get('ARGOISM_TEST_GUEST', '.')).resolve()

def assemble(out, init, files):
    seen=set()
    def put(name, data=b'', mode=stat.S_IFREG|0o644):
        if name in seen: return
        if '/' in name: put(name.rsplit('/',1)[0],mode=stat.S_IFDIR|0o755)
        seen.add(name)
        header=[len(seen)+75000,mode,0,0,1,0,len(data),0,0,0,0,len(name.encode())+1,0]
        block=('070701'+''.join('%08X'%v for v in header)+name+'\0').encode()
        fp.write(block+b'\0'*(-len(block)%4)+data+b'\0'*(-len(data)%4))
    with out.open('wb') as fp:
        fp.write(gzip.decompress((home/'initrd').read_bytes()))
        fp.write(b'\0'*(-fp.tell()%4))
        with tarfile.open(home/'data.tar.xz') as tf:
            for e in tf:
                if e.isfile() and e.name.startswith('./lib/x86_64-linux-gnu/') and len(e.name.split('/')) == 4:
                    name=e.name.split('/')[-1]
                    put(('lib64/' if name.startswith('ld-linux') else 'python/lib/')+name,tf.extractfile(e).read(),stat.S_IFREG|0o755)
        with tarfile.open(home/'python','r:gz') as tf:
            for e in tf:
                if not e.name.startswith(('python/bin/python3.12','python/lib/python3.12/','python/lib/libpython')) or '/site-packages/' in e.name: continue
                if e.isfile(): put(e.name,tf.extractfile(e).read(),stat.S_IFREG|e.mode)
                if e.issym(): put(e.name,e.linkname.encode(),stat.S_IFLNK|0o777)
        for path,data in files.items():put(path,data)
        put('launch',("""#!/bin/busybox sh
export PATH=/bin:/sbin:/usr/bin:/python/bin
/bin/busybox --install -s /bin
mount -t proc proc /proc
mount -t sysfs sys /sys
mount -t devtmpfs dev /dev
mkdir -p /tmp /work
modprobe e1000
ip link set eth0 up
ip addr add 10.0.2.15/32 dev eth0
ip route add 10.0.2.2/32 dev eth0
export LD_LIBRARY_PATH=/python/lib
export PYTHONUTF8=1
export PYTHONDONTWRITEBYTECODE=1
echo "FR18_GUEST"
uname -srmo
ip route
cd /work
"""+init+"""
echo "FR18_EXIT_$?"
poweroff -f
""").encode(),stat.S_IFREG|0o755)
        put('TRAILER!!!')
def boot(path):
    return [str(home/'vm/qemu-system-x86_64.exe'),'-machine','pc,accel=tcg','-cpu','max','-m','640',
            '-kernel',str(home/'kernel'),'-initrd',str(path),'-append','console=ttyS0 quiet rdinit=/launch panic=-1',
            '-nic','user,model=e1000,ipv6=off','-display','none','-serial','stdio','-monitor','none','-no-reboot']
