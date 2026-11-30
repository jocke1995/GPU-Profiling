# gpu-profiling: GPU-profilering i Claude Code (DX12 · PIX · NVIDIA)

Paketet innehåller tre delar:

1. **pix-mcp** (open source, installeras separat) låter Claude Code styra PIX: ta captures, exportera event-listor och läsa pipeline-state.
2. **Skillen** (`SKILL.md` + `references/`) beskriver arbetsflödet: orientera sig i en okänd kodbas, capture under kontrollerade förhållanden, rapport, drill-down, experiment och verifiering.
3. **`scripts/pix_report.py`** bygger pass-träd med inklusive och egen GPU-tid, topplista, heuristiker och före/efter-diff. Det är det som saknas i pix-mcp.

## Installation (Windows)

### 1. PIX (krävs) och Nsight Graphics (rekommenderas)
- PIX on Windows: https://devblogs.microsoft.com/pix/download/
- Nsight Graphics, för GPU Trace med NVIDIA-specifika enheter och flaskhalsar: https://developer.nvidia.com/nsight-graphics

### 2. Python 3.10+
`python --version`. Skriptet använder bara standardbiblioteket.

### 3. pix-mcp
Projektet är ett litet tredjepartsprojekt som enligt katalogen inte underhålls aktivt. Läs igenom koden innan du installerar, det är inte mycket.

```bat
git clone https://github.com/elliotttate/pix-mcp C:\tools\pix-mcp
cd C:\tools\pix-mcp
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
pix-mcp --help
```

Lägg till den i Claude Code. Kör kommandot i projektmappen, eller lägg till `-s user` så att den gäller överallt:

```bat
claude mcp add pix -e PIX_MCP_PIXTOOL="C:\Program Files\Microsoft PIX\<version>\pixtool.exe" -- C:\tools\pix-mcp\.venv\Scripts\pix-mcp.exe
```

`PIX_MCP_PIXTOOL` behövs bara om den inte hittar PIX automatiskt. Kontrollera sedan med `/mcp` i Claude Code att `pix` är ansluten.

### 4. Skillen
Packa upp mappen `gpu-profiling` till `%USERPROFILE%\.claude\skills\gpu-profiling\`, så att `SKILL.md` ligger direkt i den mappen. Starta om Claude Code.

## Användning

Öppna Claude Code i projektets repo och skriv till exempel:

- "Orientera dig i renderern och gör en karta över GPU-passen" (steg 1, ingen capture behövs)
- "Ta en PIX-capture av spelet och ge mig en rapport mot 16.67 ms"
- "Varför är shadow-passet så dyrt?"
- "Jämför before.csv och after.csv"

Skriptet går också att köra direkt:

```bat
python pix_report.py summary frame.wpix --budget-ms 16.67
python pix_report.py diff before.wpix after.wpix
python pix_report.py summary frame.csv --budget-ms 16.67
python pix_report.py summary index.sqlite --depth 3 --queue compute
python pix_report.py diff before.csv after.csv
```

En `.wpix` exporteras automatiskt med pixtool (senaste PIX-installationen hittas själv, annars `--pixtool` eller miljövariabeln `PIXTOOL`). Exporten sparas som `<capture>.events.csv` bredvid filen och återanvänds nästa gång; `--refresh` tvingar ny export. Exporten spelar upp capturen på GPU:n, så det tar en stund och kräver samma GPU/drivrutin som capturen helst. Hittar den ingen GPU-tid: kör `pixtool open-capture X.wpix list-counters` och skicka rätt räknare med `--pix-counters`.

Logg och rapporter hamnar i `profiling/` i repot.

## Kända begränsningar
- Skriptet är testat mot syntetiska event-listor i flera format: djupkolumn, parent-ID, begin/end-markörer och pix-mcp:s SQLite-schema. Exakt vilka kolumnnamn pixtool skriver kan variera mellan PIX-versioner. Börja därför med att kolla rubrikraderna i rapporten (vilken duration-kolumn och vilken hierarki som hittades). Blev det fel, använd `--duration-col` och `--unit`.
- GPU captures är replays där köer inte överlappar. Async compute-effekter syns bara i en Timing Capture eller i Nsight.
- NVIDIA-hårdvaruräknare i PIX beror på drivrutin och GPU. Nsight GPU Trace är facit för NVIDIA-specifika flaskhalsar.
