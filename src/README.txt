ArchR DTB Overlay Generator, offline edition
============================================

Same generator as https://arch-r.io/overlay-generator/, without the website.

THE EASY WAY: THE READY-MADE PROGRAM (NO PYTHON NEEDED)
  Download the program for your computer from
  https://arch-r.io/overlay-generator/ (button "Download offline generator"):
    Windows   ArchR-Overlay-Generator-Windows-x64.exe
    macOS     ArchR-Overlay-Generator-macOS-AppleSilicon.zip (M1, M2, M3...)
              ArchR-Overlay-Generator-macOS-Intel.zip
    Linux     ArchR-Overlay-Generator-Linux-x64
  Double-click it and answer the questions. That is all.

  Português: baixe o programa do seu computador na página acima, dê dois
             cliques e responda às perguntas. Não precisa instalar nada.
  Español:   descarga el programa para tu ordenador en la página de arriba,
             haz doble clic y responde las preguntas. No hace falta instalar nada.
  Русский:   скачайте программу для вашего компьютера на странице выше,
             запустите двойным щелчком и ответьте на вопросы. Ничего
             устанавливать не нужно.

THIS ZIP: THE SAME PROGRAM AS A PYTHON SCRIPT
  It needs Python 3.7 or newer and nothing else. Do not run pip: the fdt
  library it uses is already in this folder.
    Linux/macOS: Python is already installed on almost every system.
                 Run ./generate.sh (or: python3 archr_dtbo_tui.py)
                 If your unzip tool dropped the executable bit: chmod +x generate.sh
    Windows:     install Python from https://www.python.org/downloads/ and
                 tick "Add python.exe to PATH". Then double-click generate.bat.

  The program asks, step by step, in English, Portuguese, Spanish or Russian:
    1. the .dtb file of the console's ORIGINAL card (drag it into the window,
       or pick it from the list of .dtb files it finds on the cards),
    2. the console model,
    3. the options (the standard ones are recommended the first time),
    4. and saves mipi-panel.dtbo next to the program, telling where it is.
  If the card with Arch R is in the computer, it offers to copy the file
  there for you.

WHAT TO DO WITH THE RESULT
  The file goes to the ARCHR partition of the card with Arch R, in the
  overlays folder, named exactly mipi-panel.dtbo:

    <ARCHR partition>/overlays/mipi-panel.dtbo

  That is the path extlinux.conf already points at (FDTOVERLAYS
  /overlays/mipi-panel.dtbo), so there is nothing else to configure. On the
  running console the same file is /flash/overlays/mipi-panel.dtbo.

  The name matters. An overlay left as mipi-panel-something.dtbo, or dropped
  anywhere else, is simply not loaded, and the console boots with a blank
  screen exactly as before.

SOUND, BUTTON AND USB PROBLEMS
  Run the program again and answer "n" to "Use the standard settings?". It
  then asks about each problem (speaker silent, A and B swapped, Wi-Fi
  dongle off, console freezing...). Answer yes only to what you see.

COMMAND LINE (FOR THOSE WHO WANT IT)
  The script takes the same arguments as before:

    python3 archr_dtbo.py rk3326-r36s-linux.dtb SDORIG -o mipi-panel.dtbo

  and the ready-made program takes them too:

    ArchR-Overlay-Generator-Windows-x64.exe rk3326-r36s-linux.dtb SDORIG -o mipi-panel.dtbo

  The first argument is the DTB from your console's original firmware. The
  second is the option string. -o is where the overlay is written; without
  it the overlay goes to standard output.

  Console option strings:
    SDORIG          R36S Original
    SDCLONE         R36S Clone
    SDORIG-NAm      R36S Soysauce
    SDCLONE-RK915   R36T / R36T Max (built-in SDIO Wi-Fi)
    SDCLONE-USBMUX  R36Max2 (built-in USB Wi-Fi)
    SDRG351V        Anbernic RG351V (panel only, on the RG351V base)

  Extra flags go before it with a dash, exactly as the website builds them:
    LSi / RSi  invert the left / right stick
    JPk36      K36 joypad layout (2 sticks)      JPmm  My Mini (1 stick)
    DR90, DR180, DR270   screen rotation
    HPi   the speaker only plays after you plug headphones in
    SRs   the headphones play but the speaker stays silent
    AMP   R36S Clone: speaker still silent, SRs did not help
    ABs   A and B do each other's job everywhere, RetroArch included
    OTG   R36S: a Wi-Fi dongle does not turn on in the USB port
    WL9   R36XX: the built-in Wi-Fi never finds networks (LDO9 on at 3.3 V;
          only on that board, on others LDO9 feeds a part that 3.3 V can damage)
    SD2S  games on the second card stutter, the slot drops to 50 MHz
    CCK   the screen shows a duplicated or shifted picture (continuous DSI
          clock; some R36S Clone V20 boards)
  For example: python3 archr_dtbo.py rk3326-r36s-linux.dtb SRs-SDCLONE

  When your DTB differs from the ArchR base (LED pins, stick range...), the
  stock value goes in by default. --list prints the differences, and
  --keep-base takes the keys to keep on the ArchR value, separated by commas:

    python3 archr_dtbo.py rk3326-r36s-linux.dtb SDCLONE --list
    python3 archr_dtbo.py rk3326-r36s-linux.dtb SDCLONE \
        --keep-base joypad/abs_ry-p-tuning,leds/charge_blue_gpio -o mipi-panel.dtbo

  Processor speed: the ArchR table (up to 1416 MHz) unless you ask:
    --safe-cpu    cap it at 1296 MHz: for a console that does not start
                  (power light on, screen dark), restarts or freezes
    --stock-cpu   use your stock DTB's own processor table

  Options of the step-by-step program only: --lang en|pt|es|ru,
  --out-dir DIR, --no-pause, --version.

TROUBLESHOOTING
  "python: command not found" / "'python' is not recognized"
      Python is not installed or not on PATH. Use the ready-made program
      instead (see the top of this file).

  "ModuleNotFoundError: No module named 'fdt'"
      You moved the scripts out of this folder. Keep archr_dtbo.py,
      archr_dtbo_tui.py, the fdt folder and archr-bases together.

  "anti-gap: base not available"
      The archr-bases folder is missing or was moved. Keep it next to the
      script.

  Windows says "Windows protected your PC" for the .exe
      The program is not signed with a paid certificate. Click "More info",
      then "Run anyway".

  macOS says the program "cannot be opened"
      Open System Settings > Privacy & Security, scroll down and click
      "Open Anyway" next to the program's name. Then double-click it again.

  Something else
      The program saves archr-overlay-log.txt next to mipi-panel.dtbo.
      Send that file with your question: https://github.com/archr-linux/Arch-R/issues

CONTENTS
  archr_dtbo_tui.py  the step-by-step program (questions in the terminal)
  archr_dtbo.py      the generator (identical to the one the website runs)
  archr-bases/       ArchR base device trees the generator mirrors from
  fdt/               device tree library, pure Python, BSD licensed
  generate.sh        starts the program on Linux and macOS
  generate.bat       starts the program on Windows
