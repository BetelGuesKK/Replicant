# REPLICANT

**Um HD virtual para Windows que guarda seus arquivos no Telegram.**
Monte uma unidade (`R:`) no Explorer e use como qualquer pasta: copie, abra, apague. Por baixo, tudo vai para um canal privado só seu.

Interface minimalista inspirada no YoRHa OS de *NieR: Automata*. Roda na bandeja do sistema: fechar a janela não desmonta a unidade.

> English: a Windows virtual drive that stores your files in a private Telegram channel (WinFsp + Telethon).

---

## Recursos

- Unidade de disco de verdade no Explorer, com o nome e a letra que você escolher
- Armazenamento no Telegram, sem limite fixo de espaço (arquivos grandes são divididos em partes de até ~1,9 GB)
- Leitura sob demanda: só baixa o que você abre
- Envio em segundo plano, com contador de arquivos pendentes
- Fica na bandeja do sistema; opção de montar sozinho e de abrir junto com o Windows
- Login por QR Code ou por código/SMS, com suporte à verificação em duas etapas
- Versão portátil: sem instalador e sem precisar de Python
- Envio robusto: cada parte é conferida no Telegram (tamanho exato); se falhar ou vier incompleta, tenta de novo sem reenviar o que já subiu; conexão travada é cancelada e refeita; erros temporários de gravação no disco são repetidos
- Vários arquivos sobem ao mesmo tempo (3 por padrão)
- Proteção contra o bloqueio do Telegram (FloodWait): limite de mensagens por minuto para todos os envios juntos (20 por padrão), pausa geral quando o Telegram manda esperar (mais uma folga de 30 s) e redução automática do ritmo depois de um aviso. Tudo configurável na tela **AJUSTES** (ou no `config.json`: `envios_paralelos` 1 a 6, `limite_por_minuto` 1 a 120, `folga_flood` 0 a 600)

## Como usar

1. Baixe o `Replicant-portatil-win64.zip` na aba **[Releases](../../releases)**, extraia a pasta inteira e abra o `Replicant.exe`.
2. Se faltar o **WinFsp** (o componente que cria a unidade), o app mostra um botão para instalar. Também dá para baixar em <https://winfsp.dev/rel/>.
3. Crie sua chave grátis em <https://my.telegram.org/apps>:
   - entre com o seu número do Telegram;
   - em *App title* e *Short name* escreva qualquer nome (ex.: Replicant);
   - em *Platform* escolha **Desktop**;
   - clique em *Create application* e copie o `api_id` e o `api_hash`.
4. Cole a chave no Replicant, entre na conta (QR Code ou código) e clique em **MONTAR**.

Seus dados ficam em `%APPDATA%\Replicant` (login, índice e registro).
**Nunca compartilhe os arquivos `sessao*`**: eles são o seu login do Telegram.

## Sair e fechar

- **X da janela:** só esconde o app na bandeja. A unidade continua montada.
- **Desmontar / Sair:** espera os envios pendentes terminarem.
- **Forçar saída:** fecha na hora. O que não terminou de subir fica guardado em `%APPDATA%\Replicant\spool` e sobe na próxima vez que você montar.

## Gerar o executável (para desenvolvedores)

Precisa do Python 3.12 (`winget install -e --id Python.Python.3.12`).

```bat
build.bat
```

Gera `dist\Replicant\Replicant.exe` e o zip `dist\Replicant-portatil-win64.zip`.
Para rodar direto do código, sem gerar o .exe: `rodar.bat`.

Ao criar uma tag (`git tag v1.0 && git push --tags`), o workflow `.github/workflows/release.yml` faz o build e anexa o zip à Release automaticamente.

## Como funciona

- **WinFsp + fusepy** criam a unidade no Windows.
- **Telethon** (conta de usuário, MTProto) envia e baixa os arquivos de um canal privado.
- Um índice local em JSON liga cada caminho às mensagens do canal.
- Escritas vão primeiro para uma cópia local (spool) e sobem em segundo plano ao fechar o arquivo.

## Avisos importantes

- **Apagar um arquivo na unidade apaga a mensagem no Telegram de vez.** Não existe lixeira.
- Arquivos novos passam primeiro por uma cópia temporária no disco do PC (`%APPDATA%\Replicant\spool`) até terminarem de subir. Ao mover um jogo grande, deixe espaço livre nesse disco; se ele quase encher, o Replicant segura a cópia até os envios liberarem espaço.
- Se o disco do spool encher, a cópia fica esperando (pode levar horas) enquanto os envios andarem. Só dá erro de "sem espaço" se não houver nada para liberar ou se nada subir por 30 minutos seguidos. Um arquivo gigante precisa caber inteiro no disco, porque só começa a subir quando é fechado.
- O índice é gravado no máximo 1 vez por segundo e há uma cópia de segurança (`indice.bak`). A cópia local de um arquivo só é apagada depois que o índice novo está no disco.
- Não use como único backup de coisas importantes.
- Use por sua conta e risco e respeite os [Termos de Serviço do Telegram](https://telegram.org/tos).
- Se você perder a pasta `%APPDATA%\Replicant`, perde o índice (os arquivos continuam no canal, mas o app não sabe mais onde cada um está).

## Licença

[MIT](LICENSE).

Dependências: Telethon (MIT), fusepy (ISC), qrcode (BSD), pystray (LGPL-3), Pillow (HPND).
O WinFsp (GPLv3 com exceção FLOSS) não é distribuído junto: é instalado à parte.
