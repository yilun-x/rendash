"""Build the Windows GUI launcher with Roslyn and .NET Framework reference assemblies."""
from pathlib import Path
import os
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def main():
    default = (r"C:\Program Files (x86)\Reference Assemblies\Microsoft\Framework\.NETFramework\v4.8"
               if os.name == "nt" else "/Library/Frameworks/Mono.framework/Versions/Current/lib/mono/4.8-api")
    refs = Path(os.environ.get("RENDASH_FRAMEWORK_REFS", default))
    sdk = subprocess.check_output(["dotnet", "--list-sdks"], text=True).splitlines()[-1]
    version, folder = sdk.split(" [", 1)
    compiler = Path(folder.rstrip("]")) / version / "Roslyn/bincore/csc.dll"
    subprocess.run(["dotnet", str(compiler), "-noconfig", "-nostdlib+", "-nologo", "-deterministic+",
                    "-target:winexe", "-platform:anycpu", "-optimize+", "-debug-", "-warnaserror+",
                    "-reference:" + str(refs / "mscorlib.dll"), "-reference:" + str(refs / "System.dll"),
                    "-reference:" + str(refs / "System.Core.dll"), "-win32icon:rendash_node/rendash.ico",
                    "-out:tools/windows/Rendash.exe", "tools/windows/Launcher.cs"], cwd=ROOT, check=True)


if __name__ == "__main__":
    main()
