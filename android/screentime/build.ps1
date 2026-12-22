# No Gradle / Android Studio: aapt2 link -> javac -> d8 -> zipalign -> apksigner
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File android\screentime\build.ps1
$ErrorActionPreference = 'Stop'

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$sdk = if ($env:ANDROID_HOME) { $env:ANDROID_HOME } else { 'C:\dev\android-sdk' }
$bt = Join-Path $sdk 'build-tools\36.0.0'
$androidJar = Join-Path $sdk 'platforms\android-35\android.jar'
$aapt2 = Join-Path $bt 'aapt2.exe'
$d8 = Join-Path $bt 'd8.bat'
$zipalign = Join-Path $bt 'zipalign.exe'
$apksigner = Join-Path $bt 'apksigner.bat'
$keytool = Join-Path $env:JAVA_HOME 'bin\keytool.exe'
$javac = Join-Path $env:JAVA_HOME 'bin\javac.exe'

$build = Join-Path $here 'build'
$classes = Join-Path $build 'classes'
$dexDir = Join-Path $build 'dex'
$dist = Join-Path $here 'dist'
$keystore = Join-Path $here 'keystore.jks'
$ksPass = $env:SILHOUETTE_KS_PASS
if (-not $ksPass) { throw '请先设置环境变量 SILHOUETTE_KS_PASS（keystore 密码不写进源码）' }
$apkName = 'silhouette-screentime.apk'

foreach ($d in @($build, $classes, $dexDir, $dist)) {
    if (Test-Path $d) { Remove-Item -Recurse -Force $d }
    New-Item -ItemType Directory -Force -Path $d | Out-Null
}

Write-Host '== 1. aapt2 link (manifest only, no res)'
$unsigned = Join-Path $build 'unsigned.apk'
& $aapt2 link --manifest (Join-Path $here 'AndroidManifest.xml') -I $androidJar -o $unsigned
if ($LASTEXITCODE -ne 0) { throw 'aapt2 link failed' }

Write-Host '== 2. javac'
$sources = Get-ChildItem -Recurse -Filter *.java (Join-Path $here 'src') | ForEach-Object { $_.FullName }
& $javac -encoding UTF-8 --release 8 -Xlint:-options -classpath $androidJar -d $classes @sources
if ($LASTEXITCODE -ne 0) { throw 'javac failed' }

Write-Host '== 3. d8'
$classFiles = Get-ChildItem -Recurse -Filter *.class $classes | ForEach-Object { $_.FullName }
& cmd /c "`"$d8`" --release --lib `"$androidJar`" --min-api 29 --output `"$dexDir`" $($classFiles -join ' ')"
if ($LASTEXITCODE -ne 0) { throw 'd8 failed' }
if (-not (Test-Path (Join-Path $dexDir 'classes.dex'))) { throw 'classes.dex not produced' }

Write-Host '== 4. add classes.dex into APK'
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [System.IO.Compression.ZipFile]::Open($unsigned, 'Update')
try {
    $entry = $zip.CreateEntry('classes.dex')
    $in = [System.IO.File]::OpenRead((Join-Path $dexDir 'classes.dex'))
    $out = $entry.Open()
    try { $in.CopyTo($out) } finally { $out.Close(); $in.Close() }
} finally { $zip.Dispose() }

Write-Host '== 5. zipalign'
$aligned = Join-Path $build 'aligned.apk'
& $zipalign -f -p 4 $unsigned $aligned
if ($LASTEXITCODE -ne 0) { throw 'zipalign failed' }

Write-Host '== 6. sign (generate a local keystore on first run)'
if (-not (Test-Path $keystore)) {
    & $keytool -genkeypair -keystore $keystore -alias screentime -keyalg RSA -keysize 2048 `
        -validity 10000 -storepass $ksPass -keypass $ksPass `
        -dname 'CN=silhouette-screentime, O=personal, C=CN'
    if ($LASTEXITCODE -ne 0) { throw 'keytool failed' }
}
$finalApk = Join-Path $dist $apkName
& cmd /c "`"$apksigner`" sign --ks `"$keystore`" --ks-pass pass:$ksPass --key-pass pass:$ksPass --out `"$finalApk`" `"$aligned`""
if ($LASTEXITCODE -ne 0) { throw 'apksigner sign failed' }

Write-Host '== 7. verify'
& cmd /c "`"$apksigner`" verify --print-certs `"$finalApk`"" | Select-Object -First 4
& $aapt2 dump badging $finalApk | Select-String -Pattern "package:|sdkVersion|application-label:"
Get-Item $finalApk | ForEach-Object { Write-Host ("OK -> {0} ({1:N0} bytes)" -f $_.FullName, $_.Length) }
