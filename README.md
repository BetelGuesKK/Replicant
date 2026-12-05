# REPLICANT

Uma unidade de disco virtual do Windows (`R:`) que guarda seus arquivos num **canal privado do Telegram**.
Interface inspirada no YoRHa OS de NieR: Automata. Fica na bandeja do sistema; fechar a janela não desmonta a unidade.

## Usar (portátil)
1. Baixe `Replicant-portatil-win64.zip` em **Releases**, extraia e abra `Replicant.exe`.
2. Se faltar o **WinFsp**, o app mostra um botão para instalar (usa o winget; ou baixe em https://winfsp.dev/rel/).
3. Pegue sua chave em https://my.telegram.org/apps (o app tem o passo a passo): dê um nome, escolha **Desktop**,
   copie `api_id` e `api_hash`.
4. Entre por QR Code ou código/SMS e clique em **MONTAR**.

Seus dados ficam em `%APPDATA%\Replicant` (login, índice, registro). **Não compartilhe a pasta `sessao*`**: ela é o seu login.

## Gerar o executável
```
build.bat
```
Cria `dist\Replicant-portatil-win64.zip`. Para publicar por tag, o workflow `.github/workflows/release.yml` faz o build e anexa o zip à Release.
Para rodar sem gerar o .exe: `rodar.bat`.

## Avisos
- Apagar um arquivo na unidade apaga a mensagem no Telegram **de vez** (não há lixeira).
- Arquivos grandes são divididos em partes de até ~1,9 GB (conta gratuita).
- Se você fechar com envios pendentes, eles ficam guardados em `%APPDATA%\Replicant\spool` e sobem na próxima vez.
- Use por sua conta e risco e respeite os Termos de Serviço do Telegram.

## Licenças de terceiros
Telethon (MIT), fusepy (ISC), qrcode (BSD), pystray (LGPL-3), Pillow (HPND). O WinFsp (GPLv3 com exceção FLOSS) não é
distribuído junto: é instalado à parte.
