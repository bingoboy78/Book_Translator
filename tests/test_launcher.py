import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


@unittest.skipUnless(os.name == 'nt', 'Windows launcher')
class LauncherTests(unittest.TestCase):
    def test_proofread_file_runs_without_intermediate_prompts(self):
        root=Path(__file__).resolve().parents[1];base=root/'tests'/'.tmp';base.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as temp:
            folder=Path(temp);source=folder/'ready,book,.epub';source.write_bytes(b'path only')
            fake=folder/'cli.py'
            fake.write_text("import sys\nassert sys.argv[1]=='workflow-proofread',sys.argv\nprint('PROOFREAD_OK')\n",encoding='utf8')
            script=(root/'Start-Translator.ps1').read_text(encoding='utf-8-sig')
            script=script.replace('$translatorRoot = $PSScriptRoot',"$translatorRoot = '"+str(root)+"'")
            script=script.replace("$translatorCli = Join-Path $translatorRoot 'translate_pdf.py'","$translatorCli = '"+str(fake)+"'")
            target=folder/'launcher.ps1';target.write_text(script,encoding='utf-8-sig')
            harness=folder/'harness.ps1'
            harness.write_text("function Read-Host { throw 'Unexpected prompt' }\n& '"+str(target)+"' -Proofread -InputFile '"+str(source)+"'\nexit $LASTEXITCODE\n",encoding='utf-8-sig')
            result=subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(harness)],capture_output=True,encoding='utf8',errors='replace',timeout=30)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            self.assertIn('PROOFREAD_OK',result.stdout)

    def test_recheck_file_runs_without_translation_or_intermediate_prompts(self):
        root=Path(__file__).resolve().parents[1];base=root/'tests'/'.tmp';base.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as temp:
            folder=Path(temp);source=folder/'ready,book,.epub';source.write_bytes(b'path only')
            fake=folder/'cli.py'
            fake.write_text("import sys\nassert sys.argv[1]=='workflow-recheck',sys.argv\nprint('RECHECK_OK')\n",encoding='utf8')
            script=(root/'Start-Translator.ps1').read_text(encoding='utf-8-sig')
            script=script.replace('$translatorRoot = $PSScriptRoot',"$translatorRoot = '"+str(root)+"'")
            script=script.replace("$translatorCli = Join-Path $translatorRoot 'translate_pdf.py'","$translatorCli = '"+str(fake)+"'")
            target=folder/'launcher.ps1';target.write_text(script,encoding='utf-8-sig')
            harness=folder/'harness.ps1'
            harness.write_text("function Read-Host { throw 'Unexpected prompt' }\n& '"+str(target)+"' -Recheck -InputFile '"+str(source)+"'\nexit $LASTEXITCODE\n",encoding='utf-8-sig')
            result=subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(harness)],capture_output=True,encoding='utf8',errors='replace',timeout=30)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            self.assertIn('RECHECK_OK',result.stdout)

    def test_dropped_epub_has_no_menu_or_model_prompt(self):
        root = Path(__file__).resolve().parents[1]
        base = root / 'tests' / '.tmp'
        base.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as temp:
            folder=Path(temp)
            source=folder/'book.epub';source.write_bytes(b'path only')
            fake=folder/'cli.py'
            fake.write_text("import sys\nif sys.argv[1]=='workflow': print('WORKFLOW_OK')\nelse: sys.exit(2)\n",encoding='utf8')
            script=(root/'Start-Translator.ps1').read_text(encoding='utf-8-sig')
            script=script.replace('$translatorRoot = $PSScriptRoot', "$translatorRoot = '"+str(root)+"'")
            script=script.replace("$translatorCli = Join-Path $translatorRoot 'translate_pdf.py'", "$translatorCli = '"+str(fake)+"'")
            target=folder/'launcher.ps1';target.write_text(script,encoding='utf-8-sig')
            harness=folder/'harness.ps1'
            harness.write_text("function Read-Host([string]$Prompt) { Write-Host ('PROMPT: ' + $Prompt); return '' }\nfunction Start-Process { }\n& '"+str(target)+"' -InputFile '"+str(source)+"'\nexit $LASTEXITCODE\n",encoding='utf-8-sig')
            result=subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(harness)],capture_output=True,encoding='utf8',errors='replace',timeout=30)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            self.assertNotIn('1 — Новая книга',result.stdout)
            prompts=[line for line in result.stdout.splitlines() if line.startswith('PROMPT:')]
            self.assertEqual(prompts,[],result.stdout)
            self.assertIn('WORKFLOW_OK',result.stdout)
            fake.write_text("import sys\nif sys.argv[1]=='auto-model': print('translategemma:4b')\nelse:\n print('PREPARE_FAILURE_TEST',file=sys.stderr)\n sys.exit(1)\n",encoding='utf8')
            failed=subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(harness)],capture_output=True,encoding='utf8',errors='replace',timeout=30)
            self.assertNotEqual(failed.returncode,0,failed.stdout+failed.stderr)
            self.assertIn('после чтения ошибки',failed.stdout)
            log_line=next(line for line in failed.stdout.splitlines() if line.startswith('Лог сохранён: '))
            log=Path(log_line.split(': ',1)[1])
            self.assertIn('PREPARE_FAILURE_TEST',log.read_text(encoding='utf-8-sig'))

    def test_dragged_paths_survive_cmd_argument_parsing(self):
        root = Path(__file__).resolve().parents[1]
        base = root / 'tests' / '.tmp'
        base.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as temp:
            folder = Path(temp)
            shutil.copyfile(root / 'Start-Translator.cmd', folder / 'Start-Translator.cmd')
            # Use the real PowerShell launcher in read-only check mode.
            wrapper = "param([string]$InputFile='')\n& '" + str(root / 'Start-Translator.ps1') + "' -Check -InputFile $InputFile\nexit $LASTEXITCODE\n"
            (folder / 'Start-Translator.ps1').write_text(wrapper, encoding='utf-8-sig')
            for name in ['book,part,.epub', 'book with spaces.pdf', 'Книга [1], часть.epub', 'book & notes!.pdf']:
                source = folder / name
                source.write_bytes(b'path test only')
                argument = str(source) if ' ' not in str(source) else '"' + str(source) + '"'
                command = '"' + str(folder / 'Start-Translator.cmd') + '" ' + argument
                result = subprocess.run('cmd.exe /d /c "' + command + '"', input='\n', capture_output=True, encoding='utf-8', errors='replace', timeout=30)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn('INPUT_OK: ' + str(source), result.stdout, result.stdout + result.stderr)

    def test_open_translator_ps1_parses_cleanly_in_windows_powershell(self):
        root = Path(__file__).resolve().parents[1]
        script = root / 'Open-Translator.ps1'
        cmd = ("$err=$null; [void][System.Management.Automation.Language.Parser]::ParseFile('"
               + str(script).replace("'", "''")
               + "',[ref]$null,[ref]$err); if($err){ $err | ForEach-Object { Write-Error $_.Message }; exit 1 }")
        result = subprocess.run(['powershell.exe', '-NoProfile', '-Command', cmd], capture_output=True, encoding='utf8', errors='replace', timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
