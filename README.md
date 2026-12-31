# Defilade Trainer

A trainer and live command panel for single-player and AI skirmish battles in **Defilade**, from 1v1 and 1v1v1 up to six sides. Built for ultrawide screens, with a compact mode for everything else.

![Command view](docs/trainer-command.png)

## Features

- **Live map** with units, bases, flags, trenches, mines, supply drops, losses and every squad's orders. Zoom, box-select, and double-click to move the game camera.
- **Spawn menu** with 77 items: infantry, squads, vehicles, aircraft, buildings, defences, paratroopers and strikes. Place them by clicking in the game itself or on the trainer's map, once or in repeating waves.
- **Templates**: one click lays out a whole position for free - a fortress base with every building, defences around a base, a bridge defence, a flag strongpoint, a defence line or an artillery park - with trenches, guns, bunkers, wire, tank traps, mines, dug-in tanks and a garrison. Everything goes only where the game allows it, and roads and gates stay open.
- **25 switches**, including god mode, infinite ammo, locked resources, instant building and training, one-hit kills and reveal map.
- **Drones you fly yourself**: endless stock and battery, no range limit, and a clear picture instead of video noise.
- **Team battles**: every player is listed with their own supply, manpower and general. Switches and commands for your side act on your own units only, not on an ally's.
- **Fine tuning** of speed, damage, rate of fire, reload, accuracy and sight, separately for you and the enemy.
- **Unit control**: move, teleport, heal, repair, rearm, promote, recruit or kill, by selection or inside a circle.
- **Information**: forces, economy, trends, outlook, squads, army lists, event feed, base attack warnings, and what each enemy general is planning.
- **Battles**: set up, start, restart, pause or leave a battle, and change the game speed.
- **Several enemies** are tracked separately, and cheats can be aimed at one or all of them.
- Presets, rebindable hotkeys, and battle reports saved as CSV files.

| Full view | Compact view |
| --- | --- |
| ![Full view](docs/trainer-full.png) | ![Compact view](docs/trainer-compact.png) |

## Download

Get `DefiladeTrainer.exe` from the [latest release](https://github.com/bolphine/defilade-trainer/releases/latest) and double-click it. You need 64-bit Windows and your own copy of the game, but not Python.

- Start it before or after the game; it connects by itself. Every cheat starts switched off.
- Close it with the window's X so that changed stats are put back.
- It keeps its settings and battle reports in the folder it is in.
- Windows or your antivirus may warn about it, because it isn't signed and, like any trainer, it changes another program's memory. If you'd rather not run the exe, run the source below or build it yourself.

## Running from source

You need Windows and 64-bit Python 3.9 or newer.

```powershell
pip install -r requirements.txt
python defilade_trainer.py
```

`.\build_exe.ps1` builds `dist\DefiladeTrainer.exe`.

## Default hotkeys

| Keys | Action |
| --- | --- |
| Ctrl+F1 / F2 | Soldiers: god mode / infinite ammo |
| Ctrl+F3 / F4 | Vehicles: god mode / infinite ammo |
| Ctrl+F5 / F6 | Lock supply / manpower |
| Ctrl+F7 | Reveal the map |
| Ctrl+F8 | Heal, repair and rearm everyone |
| Ctrl+F9 | Pause or resume |
| Ctrl+F10 / F11 | Slower / faster |
| Ctrl+F12 | Spawn the last picked item at the game camera |

## Good to know

- The trainer is for single player and AI battles.
- It was last tested with version 0.1.277 of the game. A game update may break parts of it.
- Flags and tickets belong to a whole side, so those switches also help your ally.
- The T-90M and M1A2 can't be spawned, because that version doesn't include their models.
- If the trainer is force-closed, changed stats stay in the current battle.

## Files

| File | Purpose |
| --- | --- |
| `defilade_trainer.py` | Start here: processes, memory access, switches and the trainer thread |
| `defilade_intel.py` | Reads the game state, battle snapshots, map and events |
| `defilade_actions.py` | Everything done by calling the game's own functions |
| `defilade_bridge.py` | How those calls are made |
| `defilade_drone.py` | Drones you fly yourself: range, battery and picture |
| `defilade_ui.py` | The window, full view and compact view |
| `defilade_command.py`, `defilade_map.py` | The command view and its map |
| `original/` | The trainer before the command view was added |

This is an unofficial fan project, not affiliated with the makers of Defilade. No game files are included.
