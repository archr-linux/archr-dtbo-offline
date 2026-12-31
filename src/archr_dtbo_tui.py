#!/usr/bin/env python3
"""ArchR overlay generator, step by step, in the terminal.

The front end of the offline generator. It asks the same questions as the
page at https://arch-r.io/overlay-generator/, builds the same option string
the page builds, and hands it to archr_dtbo.make_dtbo(): the engine is the
website's own archr_dtbo.py, untouched, so the result is the same file the
page would give.

Run without arguments (or with a double click on the executable) for the
questions. Any argument the engine knows (a DTB path plus options, -o,
--list, --keep-base, --safe-cpu, --stock-cpu) runs the engine's own command
line instead, exactly as `python3 archr_dtbo.py ...` does.

Options of this front end only:
  --lang en|pt|es|ru   skip the language question
  --no-pause           do not wait for Enter before closing
  --out-dir DIR        where mipi-panel.dtbo is saved (default: the
                       folder of this program)
  --version            print the engine version and its sha256

Standard library only, so PyInstaller packs it as it is.
"""

import hashlib
import io
import logging
import os
import re
import shlex
import shutil
import sys
import traceback

TUI_NAME = 'ArchR Overlay Generator'
ISSUES_URL = 'https://github.com/archr-linux/Arch-R/issues'
SITE_URL = 'https://arch-r.io/overlay-generator/'
OUT_NAME = 'mipi-panel.dtbo'
LOG_NAME = 'archr-overlay-log.txt'
DTB_MAGIC = b'\xd0\x0d\xfe\xed'


def _bundle_dir():
    """Where the engine, fdt and archr-bases live: the PyInstaller unpack
    folder in the executable, this file's folder in the zip."""
    if getattr(sys, 'frozen', False):
        return getattr(sys, '_MEIPASS', os.path.dirname(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _program_dir():
    """The folder the user sees the program in."""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


if _bundle_dir() not in sys.path:
    sys.path.insert(0, _bundle_dir())

# ---------------------------------------------------------------------------
# Texts. Keys are the same in every language; English is the fallback.
# ---------------------------------------------------------------------------

LANGS = [('en', 'English'), ('pt', 'Português'), ('es', 'Español'), ('ru', 'Русский')]

T = {
    'en': {
        'yesno': '[Y/n]', 'noyes': '[y/N]',
        'title': 'Arch R - screen overlay generator (mipi-panel.dtbo)',
        'version': 'version {v} - works without internet',
        'intro': ('This program creates the file mipi-panel.dtbo, which makes the screen\n'
                  'of your console work with Arch R. Answer the questions below. When\n'
                  'there is a recommended answer, just press Enter.'),
        'lang_q': 'Language',
        'step': 'STEP {n} of 4',
        's1': 'The .dtb file from your console\'s ORIGINAL card',
        's1_help': ('Put the ORIGINAL memory card of the console (the one it came with)\n'
                    'in this computer: the .dtb file is on it. If you have several .dtb\n'
                    'files, use the one the card\'s boot.ini loads.'),
        's1_found': 'I found these .dtb files:',
        's1_bootini': 'recommended: boot.ini loads this one',
        's1_pick': 'Type the number of one of them, or drag the .dtb file into this\nwindow and press Enter:',
        's1_drag': 'Drag the .dtb file of your console into this window and press Enter\n(or type its path). Press only Enter to look again:',
        's1_none': 'No .dtb file found yet. Is the original card in the computer?',
        's1_ok': 'File: {p}',
        's2': 'Your console model',
        's2_help': 'Pick the model you have.',
        'models': {
            'orig': 'R36S Original',
            'clone': 'R36S Clone',
            'soysauce': 'R36S Soysauce',
            'r36tmax': 'R36T / R36T Max (built-in Wi-Fi, SDIO)',
            'r36ultra': 'R36 Ultra (GR36-MB, built-in Wi-Fi, SDIO)',
            'r36max2': 'R36Max2 (built-in Wi-Fi, USB)',
            'r36h': 'R36H (HL-R36H-V21, boots as Powkiddy RGB10X)',
            'g350': 'BatleXP G350',
            'rg351v': 'Anbernic RG351V',
            'other': 'Other / none of these',
        },
        'r45h': 'R45H-V22: choose R36S Original, with the gameconsole_linux.dtb file.',
        'choose': 'Choose',
        'choose_n': 'Type a number from 1 to {n}.',
        's3': 'Options',
        's3_default': 'Use the standard settings? (recommended the first time)',
        's3_help': ('Answer each question. The answer in capitals is the recommended one;\n'
                    'Enter keeps it. Change something only if it is wrong on your console.'),
        'q_joypad': 'Joypad layout',
        'joypad': {'': 'automatic (recommended)', 'k36': 'K36 (2 sticks)', 'mm': 'My Mini (1 stick)'},
        'q_rotation': 'Screen rotation',
        'rotation': {'0': 'normal (recommended)', '90': '90 degrees', '180': '180 degrees (upside down)', '270': '270 degrees'},
        'q_lsi': 'Does the LEFT stick move the wrong way?',
        'q_rsi': 'Does the RIGHT stick move the wrong way?',
        'q_hpi': 'Does the speaker only play after you plug in headphones,\nor does the sound always go to the headphones?',
        'q_srs': 'Do the headphones play but the speaker stays silent?',
        'q_amp': 'Is the speaker still silent after the previous option?\n(R36S Clone: forces the amplified audio)',
        'q_abs': 'Do A and B do each other\'s job everywhere, RetroArch included?',
        'q_otg': 'Does a Wi-Fi dongle in the USB port not turn on?\n(if the console then vibrates non-stop, answer No next time)',
        'q_wl9': 'R36XX with built-in Wi-Fi that never finds networks?\n(keeps the PMIC\'s LDO9 on at 3.3 V; ONLY for that board: on others LDO9 feeds\nanother part and 3.3 V can damage it)',
        'q_sd2s': 'Do games on the second card stutter, with the slot dropping to 50 MHz?\n(caps the second card slot at 100 MHz)',
        'q_cck': 'Does the screen show a duplicated or shifted picture?\n(continuous DSI clock; some R36S Clone V20 boards, e.g. V20-2552)',
        'q_cpu': 'Does the console not start (light on, screen dark), restart or freeze?\n(uses the safe processor speed, 1296 MHz)',
        'rg351v_note': 'RG351V: only the screen comes from the overlay, so only the rotation is asked.',
        'r36ultra_note': 'R36 Ultra (board GR36-MB): flash the ORIGINAL image (not the clone). On the boot partition: mipi-panel.dtbo in overlays/, then extlinux/extlinux.conf.eeclone over extlinux/extlinux.conf (images up to v3.2.0: get rk3326-gameconsole-eeclone.dtb and extlinux.conf.eeclone at arch-r.io/r36ultra/).',
        'board_audio': '{board} recognized: the headphone detection is inverted (HPi) and the\nother audio options are off, the setting that plays both the speaker and\nthe headphones on this board. The standard settings use it.',
        'cpu_suggest': 'This screen (R45H/R46H) is known to freeze above 1296 MHz, so the safe processor speed was chosen. You can change it in the review below.',
        'soysauce_note': 'R36S Soysauce: if you flash with balenaEtcher, Rufus or any tool other than the Arch R Flasher, also copy extlinux/extlinux.conf.soysauce over extlinux/extlinux.conf on the boot partition. Without it the console starts with the R36S device tree and the screen stays black. The Flasher does this for you.',
        'g350_note': 'BatleXP G350: flash the CLONE image. The overlay carries only the screen; in the boot partition copy extlinux/extlinux.conf.g350 over extlinux/extlinux.conf (images before 20261207: get rk3326-batlexp-g350.dtb and extlinux.conf.g350 at arch-r.io/g350/). Only the rotation is asked.',
        's4': 'Creating the file',
        'working': 'Working...',
        'div_intro': ('Your console\'s .dtb differs from the Arch R base in {n} item(s)\n'
                      '(LED pins, stick range and similar). Usually your console\'s value is\n'
                      'right, because it describes your board.'),
        'div_q': 'Use the recommended choice? (your console\'s values; processor at the Arch R speed)',
        'div_item': '{i}/{n}  {what}',
        'div_archr': 'Arch R: {v}',
        'div_stock': 'your console: {v}',
        'div_safe': 'safe: up to 1296 MHz (for a console that does not start, restarts or freezes)',
        'recommended': 'recommended',
        'saved': 'Done! The file was created here:',
        'card_found': 'I found the Arch R card at {p}.',
        'card_q': 'Copy the file to it now?',
        'card_ok': 'Copied to {p}',
        'card_fail': 'Could not copy to the card ({e}). Copy it by hand as shown below.',
        'next': 'WHAT TO DO NOW',
        'next_steps': [
            'Put the card with Arch R in the computer.',
            'Open the partition called ARCHR (on Windows it shows up as a drive named ARCHR).',
            'Open the folder overlays.',
            'Copy mipi-panel.dtbo into it (replace the old one if asked).\n     The name must be exactly mipi-panel.dtbo.',
            'Put the card back in the console and turn it on.',
        ],
        'next_done': ['Put the card back in the console and turn it on.'],
        'retry_hint': ('If something does not work (sound, buttons, Wi-Fi), run this program\n'
                       'again and answer "n" to "Use the standard settings?".'),
        'open_q': 'Open the folder with the file now?',
        'press_enter': 'Press Enter to exit.',
        'cancelled': 'Cancelled.',
        'e_notfound': 'I could not find this file:\n   {p}\nCheck the path, or drag the file into the window again.',
        'e_folder': 'This is a folder, not a file. Looking for .dtb files in it...',
        'e_folder_none': 'There is no .dtb file in this folder.',
        'e_dtbo': 'This is an overlay (.dtbo), not the original .dtb. Pick the .dtb file\nfrom the console\'s original card.',
        'e_img': 'This is a whole card image, not the .dtb file. Put the original card in\nthe computer, open it and pick the .dtb file there.',
        'e_notdtb': 'This file is not a .dtb (device tree) file. Pick the .dtb file from the\nconsole\'s original card.',
        'e_read': 'I could not read this file ({e}).',
        'e_invalid': ('This .dtb cannot become an overlay for the model you chose.\n'
                      'Check that it is the .dtb the original boot.ini loads, and that\n'
                      'the model is right.\nTechnical detail: {e}'),
        'e_unexpected': 'Something went wrong while creating the file.\nTechnical detail: {e}',
        'e_write': 'I could not save in {d} ({e}). Saving in {h} instead.',
        'e_write_fatal': 'I could not save the file ({e}).',
        'log_hint': 'The log is in:\n   {p}\nSend this file when you ask for help: {u}',
        'retry_q': 'Try again?',
        'pick_again': 'Let us pick the file and the model again.',
    },
    'pt': {
        'yesno': '[S/n]', 'noyes': '[s/N]',
        'title': 'Arch R - gerador do overlay da tela (mipi-panel.dtbo)',
        'version': 'versão {v} - funciona sem internet',
        'intro': ('Este programa cria o arquivo mipi-panel.dtbo, que faz a tela do seu\n'
                  'console funcionar no Arch R. Responda às perguntas abaixo. Quando houver\n'
                  'uma resposta recomendada, é só apertar Enter.'),
        'lang_q': 'Idioma',
        'step': 'PASSO {n} de 4',
        's1': 'O arquivo .dtb do cartão ORIGINAL do console',
        's1_help': ('Coloque no computador o cartão de memória ORIGINAL do console (o que\n'
                    'veio com ele): o arquivo .dtb fica nele. Se houver vários .dtb, use o\n'
                    'que o boot.ini do cartão carrega.'),
        's1_found': 'Encontrei estes arquivos .dtb:',
        's1_bootini': 'recomendado: é o que o boot.ini carrega',
        's1_pick': 'Digite o número de um deles, ou arraste o arquivo .dtb para esta\njanela e aperte Enter:',
        's1_drag': 'Arraste aqui o arquivo .dtb do seu console e aperte Enter (ou digite\no caminho dele). Aperte só Enter para procurar de novo:',
        's1_none': 'Ainda não achei nenhum .dtb. O cartão original está no computador?',
        's1_ok': 'Arquivo: {p}',
        's2': 'O modelo do seu console',
        's2_help': 'Escolha o modelo que você tem.',
        'models': {
            'orig': 'R36S Original',
            'clone': 'R36S Clone',
            'soysauce': 'R36S Soysauce',
            'r36tmax': 'R36T / R36T Max (Wi-Fi interno, SDIO)',
            'r36ultra': 'R36 Ultra (GR36-MB, Wi-Fi interno, SDIO)',
            'r36max2': 'R36Max2 (Wi-Fi interno, USB)',
            'r36h': 'R36H (HL-R36H-V21, inicia como Powkiddy RGB10X)',
            'g350': 'BatleXP G350',
            'rg351v': 'Anbernic RG351V',
            'other': 'Outro / nenhum destes',
        },
        'r45h': 'R45H-V22: escolha R36S Original, com o arquivo gameconsole_linux.dtb.',
        'choose': 'Escolha',
        'choose_n': 'Digite um número de 1 a {n}.',
        's3': 'Opções',
        's3_default': 'Usar as opções padrão? (recomendado na primeira vez)',
        's3_help': ('Responda cada pergunta. A resposta em maiúscula é a recomendada; o\n'
                    'Enter fica com ela. Mude só o que estiver errado no seu console.'),
        'q_joypad': 'Layout do joypad',
        'joypad': {'': 'automático (recomendado)', 'k36': 'K36 (2 analógicos)', 'mm': 'My Mini (1 analógico)'},
        'q_rotation': 'Rotação da tela',
        'rotation': {'0': 'normal (recomendado)', '90': '90 graus', '180': '180 graus (de cabeça para baixo)', '270': '270 graus'},
        'q_lsi': 'O analógico ESQUERDO anda ao contrário?',
        'q_rsi': 'O analógico DIREITO anda ao contrário?',
        'q_hpi': 'O alto-falante só toca depois de ligar o fone, ou o som\nsempre vai para o fone?',
        'q_srs': 'O fone toca, mas o alto-falante fica mudo?',
        'q_amp': 'O alto-falante continua mudo depois da opção anterior?\n(R36S Clone: força o áudio amplificado)',
        'q_abs': 'A e B fazem a função um do outro em tudo, até no RetroArch?',
        'q_otg': 'Um adaptador Wi-Fi na porta USB não liga?\n(se o console passar a vibrar sem parar, responda Não da próxima vez)',
        'q_wl9': 'R36XX com Wi-Fi embutido que nunca encontra redes?\n(mantém o LDO9 do PMIC ligado em 3,3 V; SÓ para essa placa: em outras o LDO9\nalimenta outra peça e 3,3 V pode danificá-la)',
        'q_sd2s': 'Os jogos do 2º cartão travam, com o slot caindo para 50 MHz?\n(limita o 2º slot de cartão a 100 MHz)',
        'q_cck': 'A tela mostra a imagem duplicada ou deslocada?\n(relógio DSI contínuo; alguns R36S Clone V20, como o V20-2552)',
        'q_cpu': 'O console não liga (luz acesa, tela apagada), reinicia ou trava?\n(usa a velocidade segura do processador, 1296 MHz)',
        'rg351v_note': 'RG351V: o overlay leva só a tela, então só a rotação é perguntada.',
        'r36ultra_note': 'R36 Ultra (placa GR36-MB): grave a imagem ORIGINAL (não a clone). Na partição de boot: mipi-panel.dtbo em overlays/, depois extlinux/extlinux.conf.eeclone por cima de extlinux/extlinux.conf (imagens até a v3.2.0: baixe rk3326-gameconsole-eeclone.dtb e extlinux.conf.eeclone em arch-r.io/r36ultra/).',
        'board_audio': '{board} reconhecido: a detecção de fone vai invertida (HPi) e as outras\nopções de áudio desligadas, o ajuste que faz tocar o alto-falante e o fone\nnesta placa. As configurações padrão já usam isso.',
        'cpu_suggest': 'Esta tela (R45H/R46H) costuma travar acima de 1296 MHz, então a velocidade segura do processador foi escolhida. Você pode trocar na revisão abaixo.',
        'soysauce_note': 'R36S Soysauce: se gravar com o balenaEtcher, o Rufus ou outro programa que não seja o Arch R Flasher, copie também extlinux/extlinux.conf.soysauce por cima de extlinux/extlinux.conf na partição de boot. Sem isso o console liga com o device tree do R36S e a tela fica preta. O Flasher faz isso sozinho.',
        'g350_note': 'BatleXP G350: grave a imagem CLONE. O overlay leva só a tela; na partição de boot copie extlinux/extlinux.conf.g350 por cima de extlinux/extlinux.conf (imagens antes de 20261207: baixe rk3326-batlexp-g350.dtb e extlinux.conf.g350 em arch-r.io/g350/). Só a rotação é perguntada.',
        's4': 'Criando o arquivo',
        'working': 'Trabalhando...',
        'div_intro': ('O .dtb do seu console é diferente da base do Arch R em {n} item(ns)\n'
                      '(pinos de LED, alcance dos analógicos e parecidos). Normalmente o valor\n'
                      'do seu console é o certo, porque descreve a sua placa.'),
        'div_q': 'Usar a escolha recomendada? (valores do seu console; processador na velocidade do Arch R)',
        'div_item': '{i}/{n}  {what}',
        'div_archr': 'Arch R: {v}',
        'div_stock': 'seu console: {v}',
        'div_safe': 'seguro: até 1296 MHz (para console que não liga, reinicia ou trava)',
        'recommended': 'recomendado',
        'saved': 'Pronto! O arquivo foi criado aqui:',
        'card_found': 'Encontrei o cartão do Arch R em {p}.',
        'card_q': 'Copiar o arquivo para ele agora?',
        'card_ok': 'Copiado para {p}',
        'card_fail': 'Não consegui copiar para o cartão ({e}). Copie à mão, como abaixo.',
        'next': 'O QUE FAZER AGORA',
        'next_steps': [
            'Coloque no computador o cartão com o Arch R gravado.',
            'Abra a partição chamada ARCHR (no Windows ela aparece como uma unidade ARCHR).',
            'Entre na pasta overlays.',
            'Copie o mipi-panel.dtbo para lá (substitua o antigo se perguntar).\n     O nome tem que ser exatamente mipi-panel.dtbo.',
            'Coloque o cartão de volta no console e ligue.',
        ],
        'next_done': ['Coloque o cartão de volta no console e ligue.'],
        'retry_hint': ('Se algo não funcionar (som, botões, Wi-Fi), rode este programa de novo\n'
                       'e responda "n" em "Usar as opções padrão?".'),
        'open_q': 'Abrir agora a pasta com o arquivo?',
        'press_enter': 'Pressione Enter para sair.',
        'cancelled': 'Cancelado.',
        'e_notfound': 'Não encontrei este arquivo:\n   {p}\nConfira o caminho, ou arraste o arquivo para a janela de novo.',
        'e_folder': 'Isto é uma pasta, não um arquivo. Procurando arquivos .dtb nela...',
        'e_folder_none': 'Não há nenhum arquivo .dtb nesta pasta.',
        'e_dtbo': 'Isto é um overlay (.dtbo), não o .dtb original. Escolha o arquivo .dtb\ndo cartão original do console.',
        'e_img': 'Isto é a imagem inteira de um cartão, não o arquivo .dtb. Coloque o\ncartão original no computador, abra e escolha o .dtb que está nele.',
        'e_notdtb': 'Este arquivo não é um .dtb (device tree). Escolha o arquivo .dtb do\ncartão original do console.',
        'e_read': 'Não consegui ler este arquivo ({e}).',
        'e_invalid': ('Este .dtb não serve para gerar o overlay do modelo escolhido.\n'
                      'Confira se é o .dtb que o boot.ini original carrega e se o modelo\n'
                      'está certo.\nDetalhe técnico: {e}'),
        'e_unexpected': 'Algo deu errado ao criar o arquivo.\nDetalhe técnico: {e}',
        'e_write': 'Não consegui salvar em {d} ({e}). Vou salvar em {h}.',
        'e_write_fatal': 'Não consegui salvar o arquivo ({e}).',
        'log_hint': 'O registro está em:\n   {p}\nMande esse arquivo quando pedir ajuda: {u}',
        'retry_q': 'Tentar de novo?',
        'pick_again': 'Vamos escolher o arquivo e o modelo de novo.',
    },
    'es': {
        'yesno': '[S/n]', 'noyes': '[s/N]',
        'title': 'Arch R - generador del overlay de pantalla (mipi-panel.dtbo)',
        'version': 'versión {v} - funciona sin internet',
        'intro': ('Este programa crea el archivo mipi-panel.dtbo, que hace funcionar la\n'
                  'pantalla de tu consola con Arch R. Responde las preguntas de abajo.\n'
                  'Cuando haya una respuesta recomendada, basta con pulsar Enter.'),
        'lang_q': 'Idioma',
        'step': 'PASO {n} de 4',
        's1': 'El archivo .dtb de la tarjeta ORIGINAL de la consola',
        's1_help': ('Pon en este ordenador la tarjeta de memoria ORIGINAL de la consola (la\n'
                    'que vino con ella): el archivo .dtb está en ella. Si hay varios .dtb,\n'
                    'usa el que carga el boot.ini de la tarjeta.'),
        's1_found': 'Encontré estos archivos .dtb:',
        's1_bootini': 'recomendado: es el que carga boot.ini',
        's1_pick': 'Escribe el número de uno de ellos, o arrastra el archivo .dtb a esta\nventana y pulsa Enter:',
        's1_drag': 'Arrastra aquí el archivo .dtb de tu consola y pulsa Enter (o escribe\nsu ruta). Pulsa solo Enter para buscar de nuevo:',
        's1_none': 'Todavía no encontré ningún .dtb. ¿Está la tarjeta original en el ordenador?',
        's1_ok': 'Archivo: {p}',
        's2': 'El modelo de tu consola',
        's2_help': 'Elige el modelo que tienes.',
        'models': {
            'orig': 'R36S Original',
            'clone': 'R36S Clone',
            'soysauce': 'R36S Soysauce',
            'r36tmax': 'R36T / R36T Max (Wi-Fi interno, SDIO)',
            'r36ultra': 'R36 Ultra (GR36-MB, Wi-Fi integrado, SDIO)',
            'r36max2': 'R36Max2 (Wi-Fi interno, USB)',
            'r36h': 'R36H (HL-R36H-V21, arranca como Powkiddy RGB10X)',
            'g350': 'BatleXP G350',
            'rg351v': 'Anbernic RG351V',
            'other': 'Otro / ninguno de estos',
        },
        'r45h': 'R45H-V22: elige R36S Original, con el archivo gameconsole_linux.dtb.',
        'choose': 'Elige',
        'choose_n': 'Escribe un número del 1 al {n}.',
        's3': 'Opciones',
        's3_default': '¿Usar los ajustes estándar? (recomendado la primera vez)',
        's3_help': ('Responde cada pregunta. La respuesta en mayúscula es la recomendada;\n'
                    'Enter la mantiene. Cambia solo lo que esté mal en tu consola.'),
        'q_joypad': 'Distribución del mando',
        'joypad': {'': 'automática (recomendado)', 'k36': 'K36 (2 sticks)', 'mm': 'My Mini (1 stick)'},
        'q_rotation': 'Rotación de la pantalla',
        'rotation': {'0': 'normal (recomendado)', '90': '90 grados', '180': '180 grados (al revés)', '270': '270 grados'},
        'q_lsi': '¿El stick IZQUIERDO se mueve al revés?',
        'q_rsi': '¿El stick DERECHO se mueve al revés?',
        'q_hpi': '¿El altavoz solo suena después de conectar los auriculares, o el\nsonido siempre va a los auriculares?',
        'q_srs': '¿Los auriculares suenan pero el altavoz queda mudo?',
        'q_amp': '¿El altavoz sigue mudo después de la opción anterior?\n(R36S Clone: fuerza el audio amplificado)',
        'q_abs': '¿A y B hacen el trabajo del otro en todo, RetroArch incluido?',
        'q_otg': '¿Un adaptador Wi-Fi en el puerto USB no enciende?\n(si la consola luego vibra sin parar, responde No la próxima vez)',
        'q_wl9': '¿R36XX con Wi-Fi integrado que nunca encuentra redes?\n(mantiene el LDO9 del PMIC encendido a 3,3 V; SOLO para esa placa: en otras el LDO9\nalimenta otra pieza y 3,3 V puede dañarla)',
        'q_sd2s': '¿Los juegos de la segunda tarjeta se traban y la ranura baja a 50 MHz?\n(limita la segunda ranura de tarjeta a 100 MHz)',
        'q_cck': '¿La pantalla muestra la imagen duplicada o desplazada?\n(reloj DSI continuo; algunas R36S Clone V20, como la V20-2552)',
        'q_cpu': '¿La consola no arranca (luz encendida, pantalla negra), se reinicia o se congela?\n(usa la velocidad segura del procesador, 1296 MHz)',
        'rg351v_note': 'RG351V: el overlay lleva solo la pantalla, así que solo se pregunta la rotación.',
        'r36ultra_note': 'R36 Ultra (placa GR36-MB): graba la imagen ORIGINAL (no la clone). En la partición de arranque: mipi-panel.dtbo en overlays/, luego extlinux/extlinux.conf.eeclone sobre extlinux/extlinux.conf (imágenes hasta la v3.2.0: descarga rk3326-gameconsole-eeclone.dtb y extlinux.conf.eeclone en arch-r.io/r36ultra/).',
        'board_audio': '{board} reconocido: la detección de auriculares va invertida (HPi) y las\notras opciones de audio apagadas, el ajuste con el que suenan el altavoz y\nlos auriculares en esta placa. Los ajustes estándar ya lo usan.',
        'cpu_suggest': 'Esta pantalla (R45H/R46H) suele congelarse por encima de 1296 MHz, así que se eligió la velocidad segura del procesador. Puedes cambiarla en la revisión de abajo.',
        'soysauce_note': 'R36S Soysauce: si grabas con balenaEtcher, Rufus u otro programa que no sea el Arch R Flasher, copia también extlinux/extlinux.conf.soysauce sobre extlinux/extlinux.conf en la partición de arranque. Sin eso la consola arranca con el device tree del R36S y la pantalla queda negra. El Flasher lo hace por ti.',
        'g350_note': 'BatleXP G350: graba la imagen CLONE. El overlay lleva solo la pantalla; en la partición de arranque copia extlinux/extlinux.conf.g350 sobre extlinux/extlinux.conf (imágenes antes de 20261207: descarga rk3326-batlexp-g350.dtb y extlinux.conf.g350 en arch-r.io/g350/). Solo se pregunta la rotación.',
        's4': 'Creando el archivo',
        'working': 'Trabajando...',
        'div_intro': ('El .dtb de tu consola es distinto de la base de Arch R en {n} elemento(s)\n'
                      '(pines de LED, recorrido de los sticks y similares). Normalmente el valor\n'
                      'de tu consola es el correcto, porque describe tu placa.'),
        'div_q': '¿Usar la elección recomendada? (valores de tu consola; procesador a la velocidad de Arch R)',
        'div_item': '{i}/{n}  {what}',
        'div_archr': 'Arch R: {v}',
        'div_stock': 'tu consola: {v}',
        'div_safe': 'seguro: hasta 1296 MHz (para una consola que no arranca, se reinicia o se congela)',
        'recommended': 'recomendado',
        'saved': '¡Listo! El archivo se creó aquí:',
        'card_found': 'Encontré la tarjeta de Arch R en {p}.',
        'card_q': '¿Copiar el archivo a ella ahora?',
        'card_ok': 'Copiado a {p}',
        'card_fail': 'No pude copiar a la tarjeta ({e}). Cópialo a mano como se indica abajo.',
        'next': 'QUÉ HACER AHORA',
        'next_steps': [
            'Pon en el ordenador la tarjeta con Arch R grabado.',
            'Abre la partición llamada ARCHR (en Windows aparece como una unidad ARCHR).',
            'Entra en la carpeta overlays.',
            'Copia mipi-panel.dtbo allí (reemplaza el antiguo si pregunta).\n     El nombre tiene que ser exactamente mipi-panel.dtbo.',
            'Vuelve a poner la tarjeta en la consola y enciéndela.',
        ],
        'next_done': ['Vuelve a poner la tarjeta en la consola y enciéndela.'],
        'retry_hint': ('Si algo no funciona (sonido, botones, Wi-Fi), ejecuta este programa otra\n'
                       'vez y responde "n" en "¿Usar los ajustes estándar?".'),
        'open_q': '¿Abrir ahora la carpeta con el archivo?',
        'press_enter': 'Pulsa Enter para salir.',
        'cancelled': 'Cancelado.',
        'e_notfound': 'No encontré este archivo:\n   {p}\nRevisa la ruta, o arrastra el archivo a la ventana otra vez.',
        'e_folder': 'Esto es una carpeta, no un archivo. Buscando archivos .dtb en ella...',
        'e_folder_none': 'No hay ningún archivo .dtb en esta carpeta.',
        'e_dtbo': 'Esto es un overlay (.dtbo), no el .dtb original. Elige el archivo .dtb\nde la tarjeta original de la consola.',
        'e_img': 'Esto es la imagen entera de una tarjeta, no el archivo .dtb. Pon la\ntarjeta original en el ordenador, ábrela y elige el .dtb que hay en ella.',
        'e_notdtb': 'Este archivo no es un .dtb (device tree). Elige el archivo .dtb de la\ntarjeta original de la consola.',
        'e_read': 'No pude leer este archivo ({e}).',
        'e_invalid': ('Este .dtb no sirve para crear el overlay del modelo elegido.\n'
                      'Comprueba que es el .dtb que carga el boot.ini original y que el\n'
                      'modelo es el correcto.\nDetalle técnico: {e}'),
        'e_unexpected': 'Algo salió mal al crear el archivo.\nDetalle técnico: {e}',
        'e_write': 'No pude guardar en {d} ({e}). Lo guardo en {h}.',
        'e_write_fatal': 'No pude guardar el archivo ({e}).',
        'log_hint': 'El registro está en:\n   {p}\nEnvía este archivo cuando pidas ayuda: {u}',
        'retry_q': '¿Intentar de nuevo?',
        'pick_again': 'Volvamos a elegir el archivo y el modelo.',
    },
    'ru': {
        'yesno': '[Д/н]', 'noyes': '[д/Н]',
        'title': 'Arch R - генератор оверлея экрана (mipi-panel.dtbo)',
        'version': 'версия {v} - работает без интернета',
        'intro': ('Эта программа создаёт файл mipi-panel.dtbo, с которым экран вашей\n'
                  'консоли работает в Arch R. Ответьте на вопросы ниже. Если есть\n'
                  'рекомендуемый ответ, просто нажмите Enter.'),
        'lang_q': 'Язык',
        'step': 'ШАГ {n} из 4',
        's1': 'Файл .dtb с ОРИГИНАЛЬНОЙ карты консоли',
        's1_help': ('Вставьте в компьютер ОРИГИНАЛЬНУЮ карту памяти консоли (ту, с которой\n'
                    'она продавалась): файл .dtb находится на ней. Если файлов .dtb\n'
                    'несколько, берите тот, который загружает boot.ini на карте.'),
        's1_found': 'Найдены файлы .dtb:',
        's1_bootini': 'рекомендуется: его загружает boot.ini',
        's1_pick': 'Введите номер файла или перетащите файл .dtb в это окно и нажмите\nEnter:',
        's1_drag': 'Перетащите сюда файл .dtb вашей консоли и нажмите Enter (или введите\nпуть к нему). Нажмите только Enter, чтобы поискать снова:',
        's1_none': 'Файлы .dtb пока не найдены. Оригинальная карта вставлена в компьютер?',
        's1_ok': 'Файл: {p}',
        's2': 'Модель вашей консоли',
        's2_help': 'Выберите вашу модель.',
        'models': {
            'orig': 'R36S Original',
            'clone': 'R36S Clone',
            'soysauce': 'R36S Soysauce',
            'r36tmax': 'R36T / R36T Max (встроенный Wi-Fi, SDIO)',
            'r36ultra': 'R36 Ultra (GR36-MB, встроенный Wi-Fi, SDIO)',
            'r36max2': 'R36Max2 (встроенный Wi-Fi, USB)',
            'r36h': 'R36H (HL-R36H-V21, загружается как Powkiddy RGB10X)',
            'g350': 'BatleXP G350',
            'rg351v': 'Anbernic RG351V',
            'other': 'Другая / ни одна из этих',
        },
        'r45h': 'R45H-V22: выберите R36S Original и файл gameconsole_linux.dtb.',
        'choose': 'Выбор',
        'choose_n': 'Введите число от 1 до {n}.',
        's3': 'Параметры',
        's3_default': 'Использовать стандартные настройки? (рекомендуется в первый раз)',
        's3_help': ('Ответьте на каждый вопрос. Ответ заглавной буквой - рекомендуемый;\n'
                    'Enter оставляет его. Меняйте только то, что на вашей консоли не так.'),
        'q_joypad': 'Раскладка джойстика',
        'joypad': {'': 'автоматически (рекомендуется)', 'k36': 'K36 (2 стика)', 'mm': 'My Mini (1 стик)'},
        'q_rotation': 'Поворот экрана',
        'rotation': {'0': 'обычный (рекомендуется)', '90': '90 градусов', '180': '180 градусов (вверх ногами)', '270': '270 градусов'},
        'q_lsi': 'ЛЕВЫЙ стик работает наоборот?',
        'q_rsi': 'ПРАВЫЙ стик работает наоборот?',
        'q_hpi': 'Динамик играет только после подключения наушников, или звук\nвсегда идёт в наушники?',
        'q_srs': 'В наушниках звук есть, а динамик молчит?',
        'q_amp': 'Динамик всё ещё молчит после предыдущего параметра?\n(R36S Clone: включает усиленный звук)',
        'q_abs': 'A и B везде меняются ролями, даже в RetroArch?',
        'q_otg': 'Wi-Fi адаптер в порту USB не включается?\n(если консоль потом вибрирует без остановки, в следующий раз ответьте Нет)',
        'q_wl9': 'R36XX со встроенным Wi-Fi, который не находит сети?\n(держит LDO9 PMIC включённым на 3,3 В; ТОЛЬКО для этой платы: на других LDO9\nпитает другую деталь, и 3,3 В может её повредить)',
        'q_sd2s': 'Игры со второй карты подтормаживают, а слот падает до 50 МГц?\n(ограничивает второй слот карты до 100 МГц)',
        'q_cck': 'На экране двоится или смещается изображение?\n(непрерывный тактовый сигнал DSI; некоторые R36S Clone V20, например V20-2552)',
        'q_cpu': 'Консоль не запускается (индикатор горит, экран чёрный), перезагружается\nили зависает? (безопасная частота процессора, 1296 МГц)',
        'rg351v_note': 'RG351V: оверлей содержит только экран, поэтому спрашивается только поворот.',
        'r36ultra_note': 'R36 Ultra (плата GR36-MB): запишите образ ORIGINAL (не clone). В загрузочном разделе: mipi-panel.dtbo в overlays/, затем extlinux/extlinux.conf.eeclone поверх extlinux/extlinux.conf (образы до v3.2.0: скачайте rk3326-gameconsole-eeclone.dtb и extlinux.conf.eeclone на arch-r.io/r36ultra/).',
        'board_audio': 'Распознана плата {board}: определение наушников инвертировано (HPi), другие\nаудиоопции выключены; с этим на этой плате играют и динамик, и наушники.\nСтандартные настройки уже это используют.',
        'cpu_suggest': 'Этот экран (R45H/R46H) обычно зависает выше 1296 МГц, поэтому выбрана безопасная частота процессора. Её можно изменить в проверке ниже.',
        'soysauce_note': 'R36S Soysauce: если вы записываете через balenaEtcher, Rufus или другую программу, а не Arch R Flasher, также скопируйте extlinux/extlinux.conf.soysauce поверх extlinux/extlinux.conf в загрузочном разделе. Без этого консоль запускается с device tree R36S и экран остаётся чёрным. Flasher делает это сам.',
        'g350_note': 'BatleXP G350: запишите образ CLONE. Оверлей содержит только экран; в загрузочном разделе скопируйте extlinux/extlinux.conf.g350 поверх extlinux/extlinux.conf (образы до 20261207: скачайте rk3326-batlexp-g350.dtb и extlinux.conf.g350 на arch-r.io/g350/). Спрашивается только поворот.',
        's4': 'Создание файла',
        'working': 'Работаю...',
        'div_intro': ('Файл .dtb вашей консоли отличается от базы Arch R в {n} пункт(ах)\n'
                      '(контакты светодиодов, диапазон стиков и т. п.). Обычно значение\n'
                      'вашей консоли верное: оно описывает вашу плату.'),
        'div_q': 'Использовать рекомендуемый выбор? (значения вашей консоли; процессор на частоте Arch R)',
        'div_item': '{i}/{n}  {what}',
        'div_archr': 'Arch R: {v}',
        'div_stock': 'ваша консоль: {v}',
        'div_safe': 'безопасно: до 1296 МГц (для консоли, которая не запускается, перезагружается или зависает)',
        'recommended': 'рекомендуется',
        'saved': 'Готово! Файл создан здесь:',
        'card_found': 'Найдена карта Arch R: {p}.',
        'card_q': 'Скопировать файл на неё сейчас?',
        'card_ok': 'Скопировано в {p}',
        'card_fail': 'Не удалось скопировать на карту ({e}). Скопируйте вручную, как описано ниже.',
        'next': 'ЧТО ДЕЛАТЬ ДАЛЬШЕ',
        'next_steps': [
            'Вставьте в компьютер карту с записанным Arch R.',
            'Откройте раздел ARCHR (в Windows он виден как диск с именем ARCHR).',
            'Откройте папку overlays.',
            'Скопируйте туда mipi-panel.dtbo (замените старый, если спросят).\n     Имя должно быть ровно mipi-panel.dtbo.',
            'Вставьте карту обратно в консоль и включите её.',
        ],
        'next_done': ['Вставьте карту обратно в консоль и включите её.'],
        'retry_hint': ('Если что-то не работает (звук, кнопки, Wi-Fi), запустите программу\n'
                       'снова и ответьте "н" на вопрос "Использовать стандартные настройки?".'),
        'open_q': 'Открыть папку с файлом сейчас?',
        'press_enter': 'Нажмите Enter, чтобы выйти.',
        'cancelled': 'Отменено.',
        'e_notfound': 'Файл не найден:\n   {p}\nПроверьте путь или перетащите файл в окно ещё раз.',
        'e_folder': 'Это папка, а не файл. Ищу в ней файлы .dtb...',
        'e_folder_none': 'В этой папке нет файлов .dtb.',
        'e_dtbo': 'Это оверлей (.dtbo), а не оригинальный .dtb. Выберите файл .dtb с\nоригинальной карты консоли.',
        'e_img': 'Это образ всей карты, а не файл .dtb. Вставьте оригинальную карту в\nкомпьютер, откройте её и выберите файл .dtb на ней.',
        'e_notdtb': 'Этот файл не .dtb (device tree). Выберите файл .dtb с оригинальной\nкарты консоли.',
        'e_read': 'Не удалось прочитать файл ({e}).',
        'e_invalid': ('Из этого .dtb нельзя сделать оверлей для выбранной модели.\n'
                      'Проверьте, что это .dtb, который загружает оригинальный boot.ini,\n'
                      'и что модель выбрана верно.\nТехническая подробность: {e}'),
        'e_unexpected': 'При создании файла что-то пошло не так.\nТехническая подробность: {e}',
        'e_write': 'Не удалось сохранить в {d} ({e}). Сохраняю в {h}.',
        'e_write_fatal': 'Не удалось сохранить файл ({e}).',
        'log_hint': 'Журнал находится здесь:\n   {p}\nПришлите этот файл, когда будете просить помощи: {u}',
        'retry_q': 'Попробовать ещё раз?',
        'pick_again': 'Выберем файл и модель заново.',
    },
}

YES = {'y', 'yes', 's', 'sim', 'si', 'sí', 'д', 'да', 'j', 'ja', 'o', 'oui'}
NO = {'n', 'no', 'não', 'nao', 'н', 'нет', 'т'}

# The models in the order the page lists them, and the option string each
# one ends with: the page's buildOptsString(), flag for flag.
MODELS = ['orig', 'clone', 'soysauce', 'r36tmax', 'r36ultra', 'r36max2', 'r36h', 'g350', 'rg351v', 'other']
MODEL_FLAGS = {
    'orig': '-SDORIG',
    'clone': '-SDCLONE',
    'soysauce': '-SDORIG-NAm',
    'r36tmax': '-SDCLONE-RK915',
    'r36ultra': '-SDCLONE-RK915',
    'r36max2': '-SDCLONE-USBMUX',
    'r36h': '-SDCLONE-B10X',
    'other': '',
}


def build_opts(model, joypad='', rotation='0', lsi=False, rsi=False, hpi=False,
               srs=False, amp=False, abs_=False, otg=False, wl9=False, sd2s=False,
               cck=False):
    """The option string the page sends for the same answers."""
    if model in ('rg351v', 'g350'):
        flag = '-SDRG351V' if model == 'rg351v' else '-SDG350'
        return flag + ('-DR' + rotation if rotation != '0' else '') + ('-CCK' if cck else '')
    opts = ''
    if lsi:
        opts += '-LSi'
    if rsi:
        opts += '-RSi'
    if joypad:
        opts += '-JP' + joypad
    if rotation != '0':
        opts += '-DR' + rotation
    if hpi:
        opts += '-HPi'
    if srs:
        opts += '-SRs'
    if amp:
        opts += '-AMP'
    if abs_:
        opts += '-ABs'
    if otg:
        opts += '-OTG'
    if wl9:
        opts += '-WL9'
    if sd2s:
        opts += '-SD2S'
    if cck:
        opts += '-CCK'
    return opts + MODEL_FLAGS[model]


# ---------------------------------------------------------------------------
# Language
# ---------------------------------------------------------------------------

def _lang_from_tag(tag):
    tag = (tag or '').strip().lower().replace('-', '_')
    for code, _ in LANGS:
        if tag == code or tag.startswith(code + '_') or tag.startswith(code + '.'):
            return code
    if tag.startswith('portuguese'):
        return 'pt'
    if tag.startswith('spanish'):
        return 'es'
    if tag.startswith('russian'):
        return 'ru'
    if tag.startswith('english'):
        return 'en'
    return None


def detect_language():
    for var in ('ARCHR_LANG', 'LC_ALL', 'LC_MESSAGES', 'LANGUAGE', 'LANG'):
        value = os.environ.get(var, '')
        for part in value.split(':'):
            found = _lang_from_tag(part)
            if found:
                return found
    if os.name == 'nt':
        try:
            import ctypes
            import locale
            lcid = ctypes.windll.kernel32.GetUserDefaultUILanguage()
            found = _lang_from_tag(locale.windows_locale.get(lcid, ''))
            if found:
                return found
        except Exception:
            pass
    if sys.platform == 'darwin':
        try:
            import subprocess
            out = subprocess.run(['defaults', 'read', '-g', 'AppleLanguages'],
                                 capture_output=True, text=True, timeout=3).stdout
            m = re.search(r'"?([A-Za-z]{2}[-_A-Za-z]*)"?', out)
            found = _lang_from_tag(m.group(1)) if m else None
            if found:
                return found
        except Exception:
            pass
    try:
        import locale
        found = _lang_from_tag((locale.getlocale()[0] or ''))
        if found:
            return found
    except Exception:
        pass
    return 'en'


# ---------------------------------------------------------------------------
# Terminal
# ---------------------------------------------------------------------------

class Quit(Exception):
    """The user closed the input (Ctrl+D, Ctrl+Z, end of a piped file)."""


class Term:
    def __init__(self, lang, stdin=None, stdout=None):
        self.lang = lang
        self.stdin = stdin or sys.stdin
        self.stdout = stdout or sys.stdout
        self.color = self._color_ok()

    def t(self, key, **kw):
        text = T[self.lang].get(key, T['en'][key])
        return text.format(**kw) if kw and isinstance(text, str) else text

    def _color_ok(self):
        if os.environ.get('NO_COLOR') or not hasattr(self.stdout, 'isatty') or not self.stdout.isatty():
            return False
        if os.name == 'nt':
            try:
                import ctypes
                k = ctypes.windll.kernel32
                h = k.GetStdHandle(-11)
                mode = ctypes.c_uint32()
                if not k.GetConsoleMode(h, ctypes.byref(mode)):
                    return False
                return bool(k.SetConsoleMode(h, mode.value | 0x0004))
            except Exception:
                return False
        return True

    def _c(self, code, text):
        return f'\033[{code}m{text}\033[0m' if self.color else text

    def say(self, text=''):
        self.stdout.write(text + '\n')
        self.stdout.flush()

    def title(self, text):
        self.say()
        self.say(self._c('1;36', text))
        self.say(self._c('36', '-' * min(72, max(len(text), 20))))

    def ok(self, text):
        self.say(self._c('1;32', text))

    def warn(self, text):
        self.say(self._c('1;33', text))

    def error(self, text):
        self.say(self._c('1;31', text))

    def read(self, prompt):
        self.stdout.write(prompt + ' ')
        self.stdout.flush()
        line = self.stdin.readline()
        if not line:
            raise Quit()
        return line.rstrip('\r\n')

    def yes_no(self, question, default=True):
        hint = self.t('yesno') if default else self.t('noyes')
        while True:
            answer = self.read(f'{question} {hint}').strip().lower()
            if not answer:
                return default
            if answer in YES:
                return True
            if answer in NO:
                return False

    def choose(self, items, default=None):
        """items: list of labels. Returns the index picked."""
        for i, label in enumerate(items, 1):
            mark = '  <-- ' + self.t('recommended') if default is not None and i - 1 == default else ''
            self.say(f'  {i}) {label}{mark}')
        hint = f' [{default + 1}]' if default is not None else ''
        while True:
            answer = self.read(f'{self.t("choose")}{hint}:').strip()
            if not answer and default is not None:
                return default
            if answer.isdigit() and 1 <= int(answer) <= len(items):
                return int(answer) - 1
            self.warn(self.t('choose_n', n=len(items)))

    def pause(self):
        try:
            self.read('\n' + self.t('press_enter'))
        except (Quit, KeyboardInterrupt):
            pass


def pick_language(term_out, forced=None):
    if forced:
        return _lang_from_tag(forced) or 'en'
    detected = detect_language()
    term = Term(detected, stdout=term_out)
    term.say('Language / Idioma / Язык')
    idx = [code for code, _ in LANGS].index(detected)
    picked = term.choose([name for _, name in LANGS], default=idx)
    return LANGS[picked][0]


# ---------------------------------------------------------------------------
# Finding files
# ---------------------------------------------------------------------------

def clean_dropped_path(text):
    """A path as the terminals paste it when a file is dropped on them:
    "C:\\a b\\x.dtb" (cmd), & 'C:\\a b\\x.dtb' (PowerShell), /a\\ b/x.dtb
    (macOS Terminal), '/a b/x.dtb' (GNOME), file:///a%20b/x.dtb."""
    s = text.strip()
    if s.startswith('& '):
        s = s[2:].strip()
    if s.lower().startswith('file://'):
        from urllib.parse import unquote, urlparse
        u = urlparse(s)
        s = unquote(u.path)
        if re.match(r'^/[A-Za-z]:/', s):
            s = s[1:]
        return s
    if len(s) >= 2 and s[0] == s[-1] and s[0] in '"\'':
        return s[1:-1]
    windows_like = re.match(r'^[A-Za-z]:[\\/]', s) or s.startswith('\\\\')
    if not windows_like and ('\\' in s or '\'' in s or '"' in s):
        try:
            parts = shlex.split(s)
            if len(parts) == 1:
                return parts[0]
        except ValueError:
            pass
    return s


def _is_archr_card(root):
    conf = os.path.join(root, 'extlinux', 'extlinux.conf')
    try:
        with open(conf, 'r', encoding='utf8', errors='replace') as f:
            return 'mipi-panel.dtbo' in f.read()
    except OSError:
        return False


def mount_points():
    """Roots of the removable drives and mounted volumes, where a card
    shows up."""
    roots = []
    if os.name == 'nt':
        try:
            import ctypes
            k = ctypes.windll.kernel32
            k.SetErrorMode(1)  # no "insert a disk" dialog for empty readers
            mask = k.GetLogicalDrives()
            for i in range(2, 26):
                if mask & (1 << i):
                    root = f'{chr(65 + i)}:\\'
                    if k.GetDriveTypeW(root) in (2, 3):  # removable, fixed
                        roots.append(root)
        except Exception:
            pass
    elif sys.platform == 'darwin':
        roots += _subdirs('/Volumes')
    else:
        user = os.environ.get('USER') or os.environ.get('LOGNAME') or ''
        for base in (f'/media/{user}', f'/run/media/{user}', '/media', '/mnt'):
            roots += _subdirs(base)
    return roots


def _subdirs(path):
    try:
        return sorted(e.path for e in os.scandir(path) if e.is_dir())
    except OSError:
        return []


def _dtbs_in(folder):
    try:
        return sorted(e.path for e in os.scandir(folder)
                      if e.is_file() and e.name.lower().endswith('.dtb'))
    except OSError:
        return []


def boot_ini_dtbs(folder):
    """The .dtb names the stock boot.ini in this folder loads."""
    names = set()
    for name in ('boot.ini', 'BOOT.INI', 'Boot.ini'):
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            try:
                with open(path, 'r', encoding='utf8', errors='replace') as f:
                    for line in f:
                        if line.lstrip().startswith('#'):
                            continue
                        names.update(m.lower() for m in re.findall(r'([\w.\-]+\.dtb)\b', line))
            except OSError:
                pass
            break
    return names


def find_dtbs(extra_dirs=()):
    """(path, loaded-by-boot.ini) for every .dtb in the usual places: the
    roots of the cards, the program folder, the current folder, Downloads
    and Desktop. ArchR cards are skipped: their DTBs are not the stock one."""
    home = os.path.expanduser('~')
    folders = list(extra_dirs) + mount_points() + [
        _program_dir(), os.getcwd(),
        os.path.join(home, 'Downloads'), os.path.join(home, 'Desktop'),
    ]
    seen, found = set(), []
    for folder in folders:
        key = os.path.normcase(os.path.abspath(folder))
        if key in seen or not os.path.isdir(folder) or _is_archr_card(folder):
            continue
        seen.add(key)
        loaded = boot_ini_dtbs(folder)
        for path in _dtbs_in(folder):
            found.append((path, os.path.basename(path).lower() in loaded))
    found.sort(key=lambda p: not p[1])
    return found[:20]


def find_archr_cards():
    return [root for root in mount_points() if _is_archr_card(root)]


def check_dtb(path):
    """None when the file is a DTB, otherwise the key of the error text."""
    low = path.lower()
    if low.endswith('.dtbo'):
        return 'e_dtbo'
    if re.search(r'\.img(\.(gz|xz|zip|7z))?$', low):
        return 'e_img'
    try:
        with open(path, 'rb') as f:
            head = f.read(4)
    except OSError:
        return 'e_read'
    if head != DTB_MAGIC:
        return 'e_notdtb'
    return None


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------

def step_file(term, preset=None):
    term.title(term.t('step', n=1) + ' - ' + term.t('s1'))
    term.say(term.t('s1_help'))
    candidates_from = []
    pending = preset
    while True:
        if pending is None:
            found = find_dtbs(candidates_from)
            term.say()
            if found:
                term.say(term.t('s1_found'))
                for i, (path, loaded) in enumerate(found, 1):
                    mark = '   <-- ' + term.t('s1_bootini') if loaded else ''
                    term.say(f'  {i}) {path}{mark}')
                answer = term.read(term.t('s1_pick') + '\n>')
            else:
                term.warn(term.t('s1_none'))
                answer = term.read(term.t('s1_drag') + '\n>')
            answer = answer.strip()
            if not answer:
                continue
            if found and answer.isdigit() and 1 <= int(answer) <= len(found):
                pending = found[int(answer) - 1][0]
            else:
                pending = clean_dropped_path(answer)
        path = os.path.abspath(os.path.expanduser(pending))
        pending = None
        if os.path.isdir(path):
            term.warn(term.t('e_folder'))
            if not _dtbs_in(path):
                term.error(term.t('e_folder_none'))
            else:
                candidates_from = [path]
            continue
        if not os.path.isfile(path):
            term.error(term.t('e_notfound', p=path))
            continue
        problem = check_dtb(path)
        if problem:
            term.error(term.t(problem, e=path) if problem == 'e_read' else term.t(problem))
            continue
        term.ok(term.t('s1_ok', p=path))
        return path


def step_model(term):
    term.title(term.t('step', n=2) + ' - ' + term.t('s2'))
    term.say(term.t('s2_help'))
    term.say(term.t('r45h'))
    names = term.t('models')
    return MODELS[term.choose([names[m] for m in MODELS])]


# board_defaults() flag -> build_opts() keyword.
_PRESET_KEYS = {'HPi': 'hpi', 'SRs': 'srs', 'AMP': 'amp', 'CCK': 'cck'}


def board_preset(engine, data):
    """(board name, build_opts() keywords) for a stock DTB whose audio
    options the engine knows (issue #128), as the page pre-selects them;
    (None, {}) for any other board."""
    found = getattr(engine, 'board_defaults', lambda _d: None)(data)
    if not found:
        return None, {}
    return found['board'], {_PRESET_KEYS[f]: on for f, on in found['flags'].items()
                            if f in _PRESET_KEYS}


def step_options(term, model, preset=None, board=None):
    """The answers, as keyword arguments of build_opts(), plus safe_cpu.
    preset: answers a known board starts from (board_preset())."""
    term.title(term.t('step', n=3) + ' - ' + term.t('s3'))
    preset = dict(preset or {})
    answers = dict(preset)
    if model in ('rg351v', 'g350', 'soysauce', 'r36ultra'):
        term.say(term.t(model + '_note'))
    if preset and model not in ('rg351v', 'g350'):
        term.say(term.t('board_audio', board=board))
    if term.yes_no(term.t('s3_default'), True):
        return answers, False
    term.say(term.t('s3_help'))
    rot = term.t('rotation')
    keys = ['0', '90', '180', '270']
    if model in ('rg351v', 'g350'):
        term.say()
        term.say(term.t('q_rotation'))
        answers['rotation'] = keys[term.choose([rot[k] for k in keys], default=0)]
        term.say()
        answers['cck'] = term.yes_no(term.t('q_cck'), preset.get('cck', False))
        return answers, False
    term.say()
    term.say(term.t('q_joypad'))
    jp = term.t('joypad')
    jkeys = ['', 'k36', 'mm']
    answers['joypad'] = jkeys[term.choose([jp[k] for k in jkeys], default=0)]
    term.say()
    term.say(term.t('q_rotation'))
    answers['rotation'] = keys[term.choose([rot[k] for k in keys], default=0)]
    for key, q in (('lsi', 'q_lsi'), ('rsi', 'q_rsi'), ('hpi', 'q_hpi'), ('srs', 'q_srs'),
                   ('amp', 'q_amp'), ('abs_', 'q_abs'), ('otg', 'q_otg'),
                   ('wl9', 'q_wl9'), ('sd2s', 'q_sd2s'), ('cck', 'q_cck')):
        term.say()
        answers[key] = term.yes_no(term.t(q), preset.get(key, False))
    term.say()
    safe = term.yes_no(term.t('q_cpu'), False)
    return answers, safe


def run_engine(engine, data, opts, keep_base):
    """make_dtbo() with its log in a string, as the page runs it."""
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setLevel(logging.INFO)
    logger = logging.getLogger('archr-dtbo-tui')
    logger.setLevel(logging.INFO)
    logger.handlers = [handler]
    logger.propagate = False
    args = {'flags': [s for s in opts.split('-') if s], 'logger': logger,
            'keep_base': set(keep_base)}
    dtbo = engine.make_dtbo(data, args)
    return dtbo, buf.getvalue(), args.get('divergences', [])


def review_divergences(term, divergences, keep, safe):
    """Ask about each divergence; returns the new keep_base set."""
    keep = set(keep)
    n = len(divergences)
    for i, d in enumerate(divergences, 1):
        term.say()
        term.say(term.t('div_item', i=i, n=n, what=d['what']))
        archr = term.t('div_archr', v=d['base'])
        stock = term.t('div_stock', v=d['vendor'])
        if d['key'] == 'cpu-opp':
            default = 2 if safe else 0
            picked = term.choose([archr, stock, term.t('div_safe')], default=default)
            keep.discard('cpu-safe')
            if picked == 0:
                keep.add('cpu-opp')
            elif picked == 1:
                keep.discard('cpu-opp')
            else:
                keep.update(('cpu-opp', 'cpu-safe'))
        else:
            picked = term.choose([archr, stock], default=1)
            if picked == 0:
                keep.add(d['key'])
            else:
                keep.discard(d['key'])
    return keep


def _writable_dir(path):
    try:
        os.makedirs(path, exist_ok=True)
        probe = os.path.join(path, '.archr-write-test')
        with open(probe, 'wb') as f:
            f.write(b'')
        os.remove(probe)
        return True
    except OSError:
        return False


def save(term, out_dir, dtbo, log_text):
    home = os.path.expanduser('~')
    fallback = os.path.join(home, 'Desktop') if os.path.isdir(os.path.join(home, 'Desktop')) else home
    target_dir = out_dir
    if not _writable_dir(target_dir):
        term.warn(term.t('e_write', d=target_dir, e='read-only', h=fallback))
        target_dir = fallback
    out = os.path.join(target_dir, OUT_NAME)
    try:
        with open(out, 'wb') as f:
            f.write(dtbo)
    except OSError as e:
        if target_dir == fallback:
            raise
        term.warn(term.t('e_write', d=target_dir, e=e.strerror or e, h=fallback))
        target_dir = fallback
        out = os.path.join(target_dir, OUT_NAME)
        with open(out, 'wb') as f:
            f.write(dtbo)
    try:
        with open(os.path.join(target_dir, LOG_NAME), 'w', encoding='utf8') as f:
            f.write(log_text)
    except OSError:
        pass
    return out


def write_log(out_dir, text):
    for folder in (out_dir, os.path.expanduser('~')):
        path = os.path.join(folder, LOG_NAME)
        try:
            with open(path, 'w', encoding='utf8') as f:
                f.write(text)
            return path
        except OSError:
            continue
    return None


def open_folder(path):
    import subprocess
    try:
        if os.name == 'nt':
            subprocess.Popen(['explorer', '/select,', path])
        elif sys.platform == 'darwin':
            subprocess.Popen(['open', '-R', path])
        else:
            subprocess.Popen(['xdg-open', os.path.dirname(path)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def engine_info():
    import archr_dtbo
    path = os.path.join(_bundle_dir(), 'archr_dtbo.py')
    if not os.path.isfile(path):
        path = getattr(archr_dtbo, '__file__', path)
    try:
        with open(path, 'rb') as f:
            digest = hashlib.sha256(f.read()).hexdigest()
    except OSError:
        digest = 'unknown'
    return archr_dtbo.ARCHR_DTBO_VERSION, digest


def wizard(term, out_dir, preset_file=None, interactive_open=True):
    import archr_dtbo as engine
    version, _ = engine_info()
    term.title(TUI_NAME)
    term.say(term.t('title'))
    term.say(term.t('version', v=version))
    term.say()
    term.say(term.t('intro'))

    preset = preset_file
    while True:
        path = step_file(term, preset)
        preset = None
        with open(path, 'rb') as f:
            data = f.read()
        model = step_model(term)
        board, audio = board_preset(engine, data)
        answers, safe = step_options(term, model, audio, board)
        opts = build_opts(model, **answers)
        keep = {'cpu-opp'} | ({'cpu-safe'} if safe else set())

        term.title(term.t('step', n=4) + ' - ' + term.t('s4'))
        term.say(term.t('working'))
        header = (f'{TUI_NAME}\nengine {version}\nfile {path}\nmodel {model}\n'
                  f'flags {opts or "(none)"}\n')
        try:
            dtbo, log, divergences = run_engine(engine, data, opts, keep)
            # A panel known to freeze above 1296 MHz (R45H/R46H, issue #93)
            # starts on the safe speed, as the page pre-selects it.
            if not safe and any(d['key'] == 'cpu-opp' and d.get('suggest') == 'safe'
                                for d in divergences):
                safe = True
                keep = keep | {'cpu-opp', 'cpu-safe'}
                term.say()
                term.say(term.t('cpu_suggest'))
                dtbo, log, divergences = run_engine(engine, data, opts, keep)
            if divergences:
                term.say()
                term.say(term.t('div_intro', n=len(divergences)))
                if not term.yes_no(term.t('div_q'), True):
                    new_keep = review_divergences(term, divergences, keep, safe)
                    if new_keep != keep:
                        keep = new_keep
                        term.say(term.t('working'))
                        dtbo, log, divergences = run_engine(engine, data, opts, keep)
        except (Quit, KeyboardInterrupt):
            raise
        except RuntimeError as e:
            log_path = write_log(out_dir, header + traceback.format_exc())
            term.error(term.t('e_invalid', e=e))
            if log_path:
                term.say(term.t('log_hint', p=log_path, u=ISSUES_URL))
            if term.yes_no(term.t('retry_q'), True):
                term.say(term.t('pick_again'))
                continue
            return 1
        except Exception as e:
            log_path = write_log(out_dir, header + traceback.format_exc())
            term.error(term.t('e_unexpected', e=f'{type(e).__name__}: {e}'))
            if log_path:
                term.say(term.t('log_hint', p=log_path, u=ISSUES_URL))
            if term.yes_no(term.t('retry_q'), True):
                term.say(term.t('pick_again'))
                continue
            return 1
        break

    log_text = header + f'keep-base {",".join(sorted(keep)) or "(none)"}\n\n' + log
    try:
        out = save(term, out_dir, dtbo, log_text)
    except OSError as e:
        term.error(term.t('e_write_fatal', e=e))
        return 1
    term.say()
    term.ok(term.t('saved'))
    term.say('   ' + out)

    copied = False
    for card in find_archr_cards():
        term.say()
        term.say(term.t('card_found', p=card))
        if term.yes_no(term.t('card_q'), True):
            dest = os.path.join(card, 'overlays', OUT_NAME)
            try:
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.copyfile(out, dest)
                term.ok(term.t('card_ok', p=dest))
                copied = True
            except OSError as e:
                term.warn(term.t('card_fail', e=e.strerror or e))
        break

    term.title(term.t('next'))
    steps = term.t('next_done') if copied else term.t('next_steps')
    for i, line in enumerate(steps, 1):
        term.say(f'  {i}. {line}')
    term.say()
    term.say(term.t('retry_hint'))
    if interactive_open and not copied:
        term.say()
        if term.yes_no(term.t('open_q'), True):
            open_folder(out)
    return 0


# ---------------------------------------------------------------------------
# Entry
# ---------------------------------------------------------------------------

def _set_title():
    if os.name == 'nt':
        try:
            import ctypes
            ctypes.windll.kernel32.SetConsoleTitleW(TUI_NAME)
        except Exception:
            pass


def _utf8_streams():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors='replace')
        except Exception:
            pass


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    own = {'lang': None, 'pause': True, 'out_dir': None}
    rest = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == '--lang' and i + 1 < len(argv):
            own['lang'] = argv[i + 1]
            i += 2
            continue
        if a.startswith('--lang='):
            own['lang'] = a.split('=', 1)[1]
        elif a == '--no-pause':
            own['pause'] = False
        elif a == '--out-dir' and i + 1 < len(argv):
            own['out_dir'] = argv[i + 1]
            i += 2
            continue
        elif a == '--version':
            version, digest = engine_info()
            print(f'{TUI_NAME}\nengine {version}\nengine-sha256 {digest}')
            return 0
        else:
            rest.append(a)
        i += 1

    # A DTB dropped on the program's icon arrives as the only argument:
    # that is the question flow with the file already picked, not the
    # engine's command line (which would print the overlay to the screen).
    preset = None
    if (len(rest) == 1 and not rest[0].startswith('-') and os.path.isfile(rest[0])
            and sys.stdout.isatty()):
        preset, rest = rest[0], []

    if rest:
        import runpy
        sys.argv = [sys.argv[0]] + rest
        try:
            runpy.run_module('archr_dtbo', run_name='__main__', alter_sys=False)
        except SystemExit as e:
            return e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        return 0

    _utf8_streams()
    _set_title()
    out_dir = own['out_dir'] or _program_dir()
    lang = 'en'
    term = None
    code = 1
    try:
        lang = pick_language(sys.stdout, own['lang'])
        term = Term(lang)
        # Opening a file manager only makes sense in front of a person.
        code = wizard(term, out_dir, preset,
                      interactive_open=sys.stdin.isatty() and not os.environ.get('ARCHR_TUI_NO_OPEN'))
    except (Quit, KeyboardInterrupt):
        term = term or Term(lang)
        term.say('\n' + term.t('cancelled'))
        code = 130
    except Exception as e:
        term = term or Term(lang)
        log_path = write_log(out_dir, traceback.format_exc())
        term.error(term.t('e_unexpected', e=f'{type(e).__name__}: {e}'))
        if log_path:
            term.say(term.t('log_hint', p=log_path, u=ISSUES_URL))
        code = 1
    if own['pause']:
        (term or Term(lang)).pause()
    return code


if __name__ == '__main__':
    sys.exit(main())
