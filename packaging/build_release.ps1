param(
    [ValidateSet("auto", "cuda", "cpu")][string]$WorkerFlavor = "cuda",
    [switch]$NoClean,
    [switch]$NoArchive,
    [Alias("SkipMpvDev")][switch]$SkipMediaRuntime,
    [string]$MediaRuntimeTag = ""
)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$Python = if ($env:PYTHON_FOR_BUILD) { $env:PYTHON_FOR_BUILD } else { "py" }
$ArgsList = @("build_release.py", "--target", "windows", "--arch", "amd64", "--worker-flavor", $WorkerFlavor)
if (-not $NoClean) { $ArgsList += "--clean" }
if (-not $NoArchive) { $ArgsList += "--archive" }
if ($SkipMediaRuntime) { $ArgsList += "--skip-media-runtime" }
if ($MediaRuntimeTag) { $ArgsList += @("--media-runtime-tag", $MediaRuntimeTag) }
if ($Python -eq "py") { & py -3.12 @ArgsList } else { & $Python @ArgsList }
exit $LASTEXITCODE
