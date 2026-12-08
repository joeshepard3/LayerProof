LayerProof 0.4.4 for Windows (64-bit)
Check a 3D print before you print it. Everything runs on your computer; nothing is uploaded.
Free and open source (GNU GPL v3, see LICENSE.txt). No accounts, no ads, no telemetry.

INSTALL
  Right-click install.ps1 > Run with PowerShell. No admin rights needed.
  This adds LayerProof to the Start menu and desktop.
  (Or skip installing: open the LayerProof folder and double-click LayerProof.exe.)

USE
  Open LayerProof. It opens in its own window. Drop in a sliced .gcode or .gcode.3mf file.
  Bambu Studio: File > Export > Export plate sliced file.
  Recent checks are listed on the home page with their score and grade.

AUTOMATIC AFTER EVERY SLICE (Bambu Studio, OrcaSlicer, PrusaSlicer)
  Bambu Studio: install.ps1 adds a copy of each process preset named "... - LayerProof"
    with the hook already in it. Restart Bambu Studio and pick one of those presets.
    A project keeps the preset it was saved with: if no LayerProof window appears,
    check that the process preset name ends in "- LayerProof".
  Slice watcher: install.ps1 also starts a small background check that runs with Windows.
    If you slice a project whose preset has no hook (most MakerWorld downloads), LayerProof
    still opens and checks the slice, and names the "- LayerProof" preset to switch to
    for the optimized file. To turn it off, delete "LayerProof slice watcher" from
    shell:startup and sign out, or run uninstall.ps1.
  Or by hand: Process > Others > Post-processing scripts (turn on Advanced mode first). Add:
    "%LOCALAPPDATA%\Programs\LayerProof\LayerProof.exe" post --open;
  install.ps1 prints this line with your full path filled in.
  After each slice a small LayerProof window shows the score and what it found.
    Choose "Use optimized file" or "Keep original".
  Closing the window, or no answer for 10 minutes, always keeps your original file.
  To skip the window and optimize silently, add --no-popup to the line,
  or set the environment variable LAYERPROOF_POPUP=0.

PRINT QUEUE (Bambu Lab printers)
  Open LayerProof and click Print queue. Add checked .gcode.3mf files, put them in order,
  and send them to the printer one at a time. Files saved in your "LayerProof Queue" folder
  (in your user folder) join the queue by themselves, and the after-slice window has an
  "Also add to the print queue" box.
  Printer settings: type the printer's IP address, serial number and LAN access code
  (printer screen: Settings). The code is stored only on this PC, encrypted.
  Live status works with LAN access on. Sending a print from LayerProof also needs
  LAN Only mode with Developer Mode on, and a USB drive in the printer (P2S). Without
  that, use "Open in Studio" and press Print in Bambu Studio.
  LayerProof never starts a print by itself: before each start you confirm the plate
  is empty, and the printer must be idle or finished.

FREE AND OPEN SOURCE
  Everything is free, including the optimizer. There is no license key.
  The source code and the coupon test kit are on the project's GitHub page.
  If LayerProof saves you prints, a donation keeps it maintained.

COMMAND LINE (use layerproof-cli.exe so the output shows in your terminal)
  layerproof-cli.exe analyze part.gcode --open
  layerproof-cli.exe optimize part.gcode --mode balanced|speed|strength|quality

REQUIREMENTS
  Windows 10 or 11 with Microsoft Edge (included with Windows). Without Edge,
  LayerProof opens in your default browser instead.

UNINSTALL
  Right-click uninstall.ps1 > Run with PowerShell.

Predictions are engineering estimates. Confirm critical parts with a test print.
