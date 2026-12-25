"""Render exact source-only native standard observer task. No installer.

The Windows PowerShell action is fixed inline EncodedCommand, not a loaded
script/result evaluator and not an ExecutionPolicy override. Built-in .NET
and Windows query APIs only. Owner-specific WSL/guest channels remain unknown.
"""
from __future__ import annotations
import argparse,base64,hashlib,json,ntpath,re,subprocess,sys,xml.etree.ElementTree as ET
from pathlib import Path
if __package__:
    from . import healer_standard_observer as o
else:
    import healer_standard_observer as o

TASK='MISHKA-Clinical-Healer-Observe-Standard-Native'
PROBE='MISHKA-Clinical-Healer-Observe-Standard-Probe'
ROOT='MISHKA-Clinical-Observer-Standard-Native'
MAX_COMMAND=32500
# Compact read-only Win32 interop, compiled by built-in Windows PowerShell .NET.
CS=r'''using System;using System.Runtime.InteropServices;using System.Security.Principal;
public static class NativeObservation{
[DllImport("kernel32")]public static extern ulong GetTickCount64();[DllImport("kernel32")]static extern IntPtr GetCurrentProcess();[DllImport("kernel32")]static extern bool CloseHandle(IntPtr h);
[DllImport("advapi32",SetLastError=true)]static extern bool OpenProcessToken(IntPtr h,uint access,out IntPtr token);
[DllImport("advapi32",SetLastError=true)]static extern bool GetTokenInformation(IntPtr t,int c,IntPtr p,int n,out int r);
[DllImport("advapi32",CharSet=CharSet.Unicode)]static extern bool LookupPrivilegeName(string sys,IntPtr l,System.Text.StringBuilder name,ref int size);
static IntPtr Info(int c,out int n){IntPtr t;if(!OpenProcessToken(GetCurrentProcess(),8,out t))throw new Exception();try{GetTokenInformation(t,c,IntPtr.Zero,0,out n);if(n<1||n>262144)throw new Exception();IntPtr p=Marshal.AllocHGlobal(n);int r;if(!GetTokenInformation(t,c,p,n,out r)||r<1||r>n){Marshal.FreeHGlobal(p);throw new Exception();}return p;}finally{CloseHandle(t);}}
public static int Num(int c){int n;IntPtr p=Info(c,out n);try{if(n!=4)throw new Exception();return Marshal.ReadInt32(p);}finally{Marshal.FreeHGlobal(p);}}
public static string Integrity(){int n;IntPtr p=Info(25,out n);try{return new SecurityIdentifier(Marshal.ReadIntPtr(p)).Value;}finally{Marshal.FreeHGlobal(p);}}
public static string[] Groups(){int n;IntPtr p=Info(2,out n);try{int count=Marshal.ReadInt32(p),a=IntPtr.Size,step=IntPtr.Size*2;if(count<1||count>2048||a+count*step>n)throw new Exception();string[] x=new string[count];for(int i=0;i<count;i++){IntPtr z=IntPtr.Add(p,a+i*step);x[i]=new SecurityIdentifier(Marshal.ReadIntPtr(z)).Value+"|"+unchecked((uint)Marshal.ReadInt32(z,IntPtr.Size));}return x;}finally{Marshal.FreeHGlobal(p);}}
public static string[] Privs(){int n;IntPtr p=Info(3,out n);try{int count=Marshal.ReadInt32(p);if(count<0||count>128||4+count*12>n)throw new Exception();string[] x=new string[count];for(int i=0;i<count;i++){var b=new System.Text.StringBuilder(256);int l=256;if(!LookupPrivilegeName(null,IntPtr.Add(p,4+i*12),b,ref l))throw new Exception();x[i]=b.ToString();}return x;}finally{Marshal.FreeHGlobal(p);}}
[DllImport("advapi32",CharSet=CharSet.Unicode)]static extern IntPtr OpenSCManager(string m,string d,uint a);
[DllImport("advapi32",CharSet=CharSet.Unicode)]static extern IntPtr OpenService(IntPtr m,string s,uint a);
[DllImport("advapi32")]static extern bool CloseServiceHandle(IntPtr h);
[DllImport("advapi32")]static extern bool QueryServiceStatusEx(IntPtr s,int level,[Out] uint[] b,int n,out int r);
public static uint[] Scm(){IntPtr m=OpenSCManager(null,null,1);if(m==IntPtr.Zero)return null;try{IntPtr s=OpenService(m,"WslService",4);if(s==IntPtr.Zero)return null;try{uint[] b=new uint[9];int r;if(!QueryServiceStatusEx(s,0,b,36,out r)||b[1]<1||b[1]>7)return null;return new uint[]{b[1],b[5],b[6]};}finally{CloseServiceHandle(s);}}finally{CloseServiceHandle(m);}}
}'''

# $Config and $NativeSource are fixed data, substituted by the offline builder.
PS=r'''$ErrorActionPreference='Stop';$ProgressPreference='SilentlyContinue'
$c=ConvertFrom-Json ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__CONFIG__')))
$src=@'
__CS__
'@
try{
 $id=[Security.Principal.WindowsIdentity]::GetCurrent()
 if($id.User.Value -cne $c.observer_sid -or $id.Name.Split('\')[0] -ine [Environment]::MachineName){exit 23}
 try{Add-Type -TypeDefinition $src -ErrorAction Stop}catch{exit 23}
 if([NativeObservation]::Num(20) -ne 0){exit 22}
 if([NativeObservation]::Num(18) -ne 1 -or [NativeObservation]::Num(12) -ne 0 -or [NativeObservation]::Num(8) -ne 1 -or [NativeObservation]::Integrity() -cne 'S-1-16-8192'){exit 23}
 $bad=@('S-1-5-32-544','S-1-5-32-547','S-1-5-32-548','S-1-5-32-549','S-1-5-32-550','S-1-5-32-551','S-1-5-32-552','S-1-5-32-556','S-1-5-32-557','S-1-5-32-578','S-1-5-18','S-1-5-19','S-1-5-20','S-1-5-4','S-1-5-14','S-1-5-6');$batch=$false
 foreach($g in [NativeObservation]::Groups()){$p=$g.Split('|');if($bad -contains $p[0]){exit 23};if($p[0] -ceq 'S-1-5-3' -and ([uint32]$p[1] -band 4) -and -not ([uint32]$p[1] -band 16)){$batch=$true}}
 if(-not $batch){exit 23}
 foreach($p in [NativeObservation]::Privs()){if(@('SeChangeNotifyPrivilege','SeIncreaseWorkingSetPrivilege','SeTimeZonePrivilege','SeShutdownPrivilege','SeUndockPrivilege') -cnotcontains $p){exit 23}}
 $exe=[Diagnostics.Process]::GetCurrentProcess().MainModule.FileName
 if($exe -ine $c.powershell -or $exe -ine (Join-Path ([Environment]::SystemDirectory) 'WindowsPowerShell\v1.0\powershell.exe') -or ([int](Get-Item -LiteralPath $exe -Force).Attributes -band 1024) -or (Get-AuthenticodeSignature -LiteralPath $exe).Status -ne 'Valid' -or (Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash -ine $c.powershell_sha256){exit 23}
 if((New-Object IO.DriveInfo ([IO.Path]::GetPathRoot($c.root))).DriveType -ne 'Fixed'){exit 23}
 $state=Join-Path $c.root 'state';$admins=@('S-1-5-18','S-1-5-32-544');$ti=[Security.Principal.NTAccount]::new('NT SERVICE','TrustedInstaller').Translate([Security.Principal.SecurityIdentifier]).Value
 function Safe([string]$path,[string]$kind){
  $item=Get-Item -LiteralPath $path -Force;if([int]$item.Attributes -band 1024){return $false}
  if(($kind -eq 'file' -and $item.PSIsContainer) -or ($kind -ne 'file' -and -not $item.PSIsContainer)){return $false}
  $acl=Get-Acl -LiteralPath $path;$r=[Security.AccessControl.RawSecurityDescriptor]::new($acl.GetSecurityDescriptorBinaryForm(),0)
  if($null -eq $r.Owner -or $null -eq $r.DiscretionaryAcl -or $r.DiscretionaryAcl.Count -gt 256 -or -not ([int]$r.ControlFlags -band 4)){return $false}
  $own=@($admins);if($kind -eq 'anchor'){$own+=@($ti)}elseif($kind -eq 'file'){$own+=@($c.observer_sid)}
  if($own -notcontains $r.Owner.Value -or ($kind -in @('root','state') -and -not ([int]$r.ControlFlags -band 4096))){return $false};$grant=0L;$full=@{};$allowed=0x1200a9L;if($kind -eq 'state' -or $kind -eq 'file'){$allowed=0x1301ffL}
  foreach($ace in $r.DiscretionaryAcl){
   if($ace -isnot [Security.AccessControl.CommonAce] -or $ace.IsCallback -or $null -eq $ace.SecurityIdentifier){return $false}
   $a=$ace.SecurityIdentifier.Value;$mask=([int64]$ace.AccessMask) -band 4294967295L;$allow=$ace.AceQualifier -eq 'AccessAllowed';$inh=[int]$ace.AceFlags -band 8
   if($kind -eq 'anchor'){if($allow -and -not $inh -and $own -notcontains $a -and ($mask -band 0x500d0040L)){return $false};continue}
   if(-not $allow){return $false};if($admins -contains $a){if($mask -eq 0x1f01ff -and -not $inh){$full[$a]=$true};continue}
   if($a -cne $c.observer_sid -or ($mask -band (-bnot $allowed))){return $false};if(-not $inh){$grant=$grant -bor $mask}
  }
  if($kind -eq 'anchor'){return $true};$must=0x1200a9L;if($kind -eq 'state' -or $kind -eq 'file'){$must=0x1301bfL};return ($full.Count -eq 2 -and ($grant -band $must) -eq $must)
 }
 if(-not (Safe ([IO.Path]::GetPathRoot($c.root)) 'anchor') -or -not (Safe ([IO.Path]::GetDirectoryName($c.root)) 'anchor') -or -not (Safe $c.root 'root') -or -not (Safe $state 'state')){exit 24}
 $lock=Join-Path $state 'native-observer.lock';if((Test-Path -LiteralPath $lock) -and -not (Safe $lock 'file')){exit 24}
 $h=[IO.File]::Open($lock,'OpenOrCreate','ReadWrite','None');if(-not (Safe $lock 'file')){$h.Dispose();exit 24}
 function Snap{
  $n=@{boot_task='unknown';scm=@{state='unknown';checkpoint=$null;wait_hint_ms=$null}}
  $b64=[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($src));$expect=$c.boot_com_sha256
  $body=@'
$ErrorActionPreference='Stop';$b='unknown';$sc=@{state='unknown';checkpoint=$null;wait_hint_ms=$null}
try{$src=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('##CS##'));Add-Type -TypeDefinition $src -ErrorAction Stop;$v=[NativeObservation]::Scm();if($null -ne $v -and $v.Length -eq 3){$sc=@{state=@('unknown','stopped','start_pending','stop_pending','running','continue_pending','pause_pending','paused')[[int]$v[0]];checkpoint=$v[1];wait_hint_ms=$v[2]}}}catch{}
try{$s=New-Object -ComObject 'Schedule.Service';$s.Connect();$t=$s.GetFolder('\').GetTask('MISHKA-Clinical-Boot');$x=$t.Xml;$sha=[Security.Cryptography.SHA256]::Create();$h=([BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($x)))).Replace('-','').ToLowerInvariant();if($h -cne '##BOOT##'){$b='mismatch'}else{$v=[int]$t.State;$t=$s.GetFolder('\').GetTask('MISHKA-Clinical-Boot');$h2=([BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($t.Xml)))).Replace('-','').ToLowerInvariant();if($h2 -cne $h){$b='mismatch'}elseif($v -ge 1 -and $v -le 4){$b=@('unknown','disabled','queued','ready','running')[$v]}};$sha.Dispose()}catch{}
[Console]::Write((@{boot_task=$b;scm=$sc}|ConvertTo-Json -Compress -Depth 4))
'@
  $body=$body.Replace('##CS##',$b64).Replace('##BOOT##',$expect);$enc=[Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($body));$a='-NoProfile -NonInteractive -EncodedCommand '+$enc
  if($a.Length+$exe.Length -gt 29000){return $n}
  $si=New-Object Diagnostics.ProcessStartInfo;$si.FileName=$exe;$si.Arguments=$a;$si.UseShellExecute=$false;$si.RedirectStandardOutput=$true;$si.RedirectStandardError=$true;$si.CreateNoWindow=$true
  try{$p=[Diagnostics.Process]::Start($si);try{if(-not $p.WaitForExit(12000)){try{$p.Kill();$null=$p.WaitForExit(1000)}catch{};return $n};if($p.ExitCode -ne 0){return $n};$raw=$p.StandardOutput.ReadToEnd();if($raw.Length -gt 4096){return $n};$v=ConvertFrom-Json $raw;if(@('unknown','mismatch','ready','running','disabled','queued') -notcontains $v.boot_task){return $n};if(@('unknown','stopped','start_pending','stop_pending','running','continue_pending','pause_pending','paused') -notcontains $v.scm.state){return $n};if($v.scm.state -eq 'unknown'){$v.scm.checkpoint=$null;$v.scm.wait_hint_ms=$null}else{if($null -eq $v.scm.checkpoint -or $null -eq $v.scm.wait_hint_ms){return $n};$v.scm.checkpoint=[uint32]$v.scm.checkpoint;$v.scm.wait_hint_ms=[uint32]$v.scm.wait_hint_ms};return @{boot_task=$v.boot_task;scm=@{state=$v.scm.state;checkpoint=$v.scm.checkpoint;wait_hint_ms=$v.scm.wait_hint_ms}}}finally{$p.Dispose()}}catch{return $n}
 }
 $seq=0L;$run=[Guid]::NewGuid().ToString('N');$name='standard-native-observer-status.json';if($c.diagnostic){$name='standard-native-probe-status.json'}
 try{while($true){
  if(-not (Safe $c.root 'root') -or -not (Safe $state 'state')){exit 24};$n=Snap;$seq++
  $r=@{v=1;mode='observe_only';scope='host_only';observer='standard_batch';loop_epoch=$run;sequence=$seq;sampled_wall_ms=[DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds();sampled_monotonic_ms=[NativeObservation]::GetTickCount64();native=$n;guest=@{status='unenrolled';observation=$null;age_ms=$null};owner_native=@{status='unenrolled';observation=$null;age_ms=$null};readiness='not_attested';actual_recovery_executor=$false;diagnostic=[bool]$c.diagnostic}
  $target=Join-Path $state $name;$tmp=Join-Path $state ('.receipt-'+[Guid]::NewGuid().ToString('N'));$data=[Text.UTF8Encoding]::new($false).GetBytes(($r|ConvertTo-Json -Compress -Depth 6));if($data.Length -gt 8192){exit 24}
  if((Test-Path -LiteralPath $target) -and -not (Safe $target 'file')){exit 24}
  try{$f=[IO.File]::Open($tmp,'CreateNew','Write','None');try{$f.Write($data,0,$data.Length);$f.Flush($true)}finally{$f.Dispose()};if(-not (Safe $tmp 'file')){exit 24};if(Test-Path -LiteralPath $target){[IO.File]::Replace($tmp,$target,[NullString]::Value)}else{[IO.File]::Move($tmp,$target)};if(-not (Safe $target 'file')){exit 24}}finally{if([IO.File]::Exists($tmp)){[IO.File]::Delete($tmp)}}
  if($c.diagnostic){break};Start-Sleep -Seconds 30
 }}finally{$h.Dispose()}
}catch{exit 24}
'''


def manifest(root,powershell,observer_sid,core_sid,boot_com_sha256,powershell_sha256,diagnostic=False):
    root=o.native_path(root);powershell=o.native_path(powershell)
    if (ntpath.basename(root)!=ROOT or ntpath.basename(ntpath.dirname(root)).casefold()!='programdata' or ntpath.dirname(ntpath.dirname(root))!=root[:3]
            or not powershell.lower().endswith(r'\windows\system32\windowspowershell\v1.0\powershell.exe')
            or not o.std_sid(observer_sid) or not o.sid(core_sid) or observer_sid==core_sid or observer_sid.rsplit('-',1)[0]!=core_sid.rsplit('-',1)[0]
            or not o.digest(boot_com_sha256) or not o.digest(powershell_sha256) or type(diagnostic) is not bool):raise ValueError('native_enrollment')
    return dict(v=1,root=root,powershell=powershell,observer_sid=observer_sid,core_sid=core_sid,boot_com_sha256=boot_com_sha256,powershell_sha256=powershell_sha256,
                diagnostic=diagnostic,task=PROBE if diagnostic else TASK,mode='observe_only',actuator_enabled=False)


def valid(m):
    try:return (type(m) is dict and type(m.get('v')) is int and m.get('actuator_enabled') is False and m==manifest(m['root'],m['powershell'],m['observer_sid'],m['core_sid'],m['boot_com_sha256'],m['powershell_sha256'],m['diagnostic']))
    except (ValueError,TypeError,KeyError,AttributeError):return False


def provisioning_contract(m):
    if not valid(m):raise ValueError('manifest')
    # CREATE-only, no credentials. Administrator must separately authorize
    # and verify platform enrollment; no existing object ever reused silently.
    return dict(v=1,account_name='MishkaObserve',observer_sid=m['observer_sid'],root=m['root'],task=m['task'],
        create_only=True,standard_local=True,batch_logon_required=True,interactive_login_required=False,stored_task_password=False,
        prior_observer_disabled_required=True,root_acl=dict(owner='SYSTEM',protected=True,allow={'SYSTEM':'full','Administrators':'full',m['observer_sid']:'read_execute'}),
        state_acl=dict(owner='SYSTEM',protected=True,allow={'SYSTEM':'full','Administrators':'full',m['observer_sid']:'modify_with_delete_child'}),
        boot_task_read_acl='unchanged; unknown if inaccessible',native_actuator_enabled=False,
        task_xml_sha256=o.sha(task_xml(m)),action_source_sha256=o.sha(render(m).encode('utf-8')))


def render(m):
    if not valid(m):raise ValueError('manifest')
    # Deliberately embed only base64 config and fixed C# (nothing executable
    # sourced from a receipt, manifest field or filesystem).
    config={k:m[k] for k in ('root','powershell','observer_sid','boot_com_sha256','powershell_sha256','diagnostic')}
    return '\n'.join(line.lstrip() for line in PS.replace('__CONFIG__',base64.b64encode(o.canon(config)).decode('ascii')).replace('__CS__',CS).splitlines())+'\n'


def task_xml(m):
    src=render(m);enc=base64.b64encode(src.encode('utf-16-le')).decode('ascii');arguments='-NoProfile -NonInteractive -EncodedCommand '+enc
    if len(subprocess.list2cmdline([m['powershell']])+" "+arguments)+1>MAX_COMMAND:raise ValueError('commandline_length')
    ET.register_namespace('',o.NS);t=lambda x:'{'+o.NS+'}'+x
    r=ET.Element(t('Task'),version='1.2')
    def add(parent,name,text=None,**attrs):
        x=ET.SubElement(parent,t(name),attrs);x.text=text;return x
    reg=add(r,'RegistrationInfo');add(reg,'Description','Pre-login standard native host observation only');add(reg,'URI','\\'+m['task'])
    tr=add(r,'Triggers')
    if not m['diagnostic']:
        b=add(tr,'BootTrigger');add(b,'Enabled','true');add(b,'ExecutionTimeLimit','PT0S');add(b,'Delay','PT20S')
    pr=add(add(r,'Principals'),'Principal',id='Observer');add(pr,'UserId',m['observer_sid']);add(pr,'LogonType','S4U');add(pr,'RunLevel','LeastPrivilege')
    s=add(r,'Settings')
    for name,value in (('MultipleInstancesPolicy','IgnoreNew'),('DisallowStartIfOnBatteries','false'),('StopIfGoingOnBatteries','false'),('AllowHardTerminate','false'),('StartWhenAvailable','true'),('RunOnlyIfNetworkAvailable','false'),('AllowStartOnDemand','true'),('Enabled','true'),('Hidden','false'),('RunOnlyIfIdle','false'),('WakeToRun','false'),('ExecutionTimeLimit','PT1M' if m['diagnostic'] else 'PT0S'),('Priority','7')):add(s,name,value)
    if not m['diagnostic']:
        retry=add(s,'RestartOnFailure');add(retry,'Interval','PT1M');add(retry,'Count','3')
    exe=add(add(r,'Actions',Context='Observer'),'Exec');add(exe,'Command',m['powershell']);add(exe,'Arguments',arguments);add(exe,'WorkingDirectory',m['root'])
    return ET.tostring(r,encoding='utf-16',xml_declaration=True)


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--manifest',type=Path,required=True);p.add_argument('--manifest-sha256',required=True);a=p.parse_args(argv)
    try:
        raw=o.file_bytes(a.manifest);m=o.parse_json(raw)
        if not valid(m) or not o.digest(a.manifest_sha256) or o.sha(raw)!=a.manifest_sha256 or raw!=o.canon(m):raise ValueError('manifest')
        sys.stdout.buffer.write(task_xml(m));return 0
    except (ValueError,OSError,TypeError,KeyError,AttributeError):print('Native observer plan denied; no task registered.',file=sys.stderr);return 24

if __name__=='__main__':raise SystemExit(main())
