# GeoSpectrum legacy Access reader

This process is intentionally isolated from the FastAPI runtime. It is built as
`win-x86` because SpecDirect method libraries require the 32-bit Jet 4.0
provider. FastAPI always invokes it against an operating-system temporary copy;
the original `.MTD` file is never opened by Jet.

Build on Windows with the .NET 8 SDK:

```powershell
dotnet publish .\GeoSpectrum.LegacyReader.csproj -c Release -r win-x86
```

`read_access.ps1` is the source-equivalent 32-bit Windows PowerShell fallback
used by development and acceptance environments where the .NET SDK or an x86
.NET runtime is not installed. Both readers emit the same versioned JSON
contract and preserve BLOB length, SHA-256 and base64 bytes.

## Spectrum files

The desktop build compiles `backend/resources/legacy_reader/SpectrumStream.cs`
using the Windows .NET Framework x86 compiler and embeds the executable in the
sidecar. Source runs compile the same fixed code inside the per-read temporary
directory. The v3 transport keeps the JSONL row order and stores each BLOB as
an offset, length and SHA-256 in one sequential binary file. The reader still
accepts the PowerShell v2 file-per-field transport when the helper is unavailable.
Only a private copy is passed to Jet, in read-only mode.

The CMT viewer can request the first record of that copy for a temporary,
read-only preview. A preview has no persisted record ID. The complete import
must pass all checks and commit before the viewer can use saved records.
