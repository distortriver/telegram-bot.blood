# telegram-bot.blood

[![ci](https://github.com/distortriver/telegram-bot.blood/actions/workflows/ci.yml/badge.svg)](https://github.com/distortriver/telegram-bot.blood/actions/workflows/ci.yml)
[![release](https://img.shields.io/github/v/tag/distortriver/telegram-bot.blood?label=release&color=dc1f3a)](https://github.com/distortriver/telegram-bot.blood/releases)
[![Blood 0.0.25](https://img.shields.io/badge/Blood-0.0.25-dc1f3a)](https://blood-lang.org)
[![Bot API 10.5](https://img.shields.io/badge/Bot%20API-10.5-26a5e4)](https://core.telegram.org/bots/api)
[![license](https://img.shields.io/github/license/distortriver/telegram-bot.blood?color=dc1f3a)](LICENSE)
[![BloodPkg](https://bloodpkg.org/badge/distortriver/telegram-bot.blood.svg)](https://bloodpkg.org/pkg/distortriver/telegram-bot.blood/)

Write [Telegram](https://core.telegram.org/bots/api) bots in [Blood](https://blood-lang.org).

- **The whole Bot API.** All 194 methods and 426 types of Bot API 10.5, typed and with Telegram's own documentation, generated from its description.
- **Updates that don't get lost.** Long polling confirms an update only after you have handled it, and waits out network faults. Webhooks check the secret token for you.
- **Files both ways.** Upload from memory, by URL or by `file_id`, also inside albums, and download.
- **Tests without a token.** Every call goes through a service that Blood can replace with a stub.

[Install](#install) · [First bot](#your-first-bot) · [Calling methods](#calling-methods) · [Updates](#receiving-updates) · [Errors](#errors) · [Testing](#testing-your-bot) · [Limits](#limits)

> [!WARNING]
> Not for production yet: Blood is pre-alpha, and its TLS and cryptography are unaudited.

## Install

You need Blood 0.0.25. In a new project (`blood new mybot`), replace `package.blood` with this. It says where the library is and what it may use, such as the network:

```blood
Package {
    name: "mybot"
    entry: "mybot.main"
    deps: [
        Dep {
            name: "telegram"
            source: .Git { url: "https://github.com/distortriver/telegram-bot.blood", tag: "v0.1.0" }
            caps: [.Clock, .Fs, .Net, .Process, .Random, .Scheduler]
        }
    ]
    grants: [
        Grant { via: ["telegram", "http"], caps: [.Clock, .Fs, .Net, .Process, .Random, .Scheduler] }
        Grant { via: ["telegram", "http", "schedule"], caps: [.Clock] }
        Grant { via: ["telegram", "http", "tls"], caps: [.Fs] }
        Grant { via: ["telegram", "http", "tls.io"], caps: [.Fs, .Net] }
    ]
}
```

In a project you already have, put those `grants` in your `package.blood`, or in `workspace.blood` if there is one, and run:

```sh
blood pkg add github:distortriver/telegram-bot.blood@v0.1.0 --name telegram --caps=.Clock,.Fs,.Net,.Process,.Random,.Scheduler
```

## Your first bot

Put this in `main.blood`:

```blood
namespace mybot

pub fn main() -> u8 {
    provide { http.Client.Host, std.Log.Null } {
        let bot = telegram.Bot.new(std.sys.Env.var("TELEGRAM_BOT_TOKEN") ?? "")
        try {
            let updates = bot.poller()
            while true {
                for update in updates.next()? {
                    // Someone who blocked the bot must not stop it for the others.
                    answer(bot, update) catch { e => std.sys.Stdio.eprintln(e.describe()) }
                }
            }
            0
        } catch {
            e => {
                std.sys.Stdio.eprintln(e.describe())
                1
            }
        }
    }
}

fn answer(bot: telegram.Bot, update: telegram.Update) needs { http.Client } fails { telegram.Error } {
    if update.kind is .Message(m) && m.text is .Some(text) {
        let _ = bot.reply(m, "You said: $text")?
    }
}
```

Get a token from [@BotFather](https://t.me/BotFather), then:

```sh
blood pkg lock
TELEGRAM_BOT_TOKEN=123:abc blood run
```

[`example/main.blood`](example/main.blood) is a longer one, with a command, a button and files. In a clone of this repository, run it with `blood run echo_bot.main`.

## Calling methods

`sendMessage` is `bot.send_message`, and its parameters have the names Telegram gives them. Two fields differ: `type` is a keyword in Blood, so it's `kind`, and an optional parameter takes `.Some(..)`.

```blood
let sent = bot.send_message(
    chat_id: .Some(.Id(42)),            // or .Username("@channel")
    text: "Pick <b>one</b>",
    parse_mode: .Some("HTML"),
    reply_markup: .Some(.InlineKeyboard(.{ inline_keyboard: [[.{ text: "Yes", callback_data: .Some("y") }]] })),
)?
```

Put text from users through `telegram.escape_html` when `parse_mode` is HTML.

Files go the same way everywhere, also inside an album:

```blood
bot.send_document(chat_id: .Some(.Id(42)), document: telegram.InputFile.upload("report.pdf", move bytes))?
bot.send_photo(chat_id: .Some(.Id(42)), photo: .FileId(photo.file_id.clone()))?   // already on Telegram
bot.send_photo(chat_id: .Some(.Id(42)), photo: .Url("https://example.com/1.jpg"))?
let bytes = bot.download(document.file_id)?
```

A few fields are `Boxed`, because a message can hold a message: read them with `.view()` and make them with `telegram.Boxed.new(..)`.

## Receiving updates

**Long polling.** `poller.next()` gives the next updates and confirms the ones before. If the program stops halfway, those updates come again, so none is lost. It waits out network faults and Telegram's own errors, and fails when waiting can't help, such as with a wrong token. Call `poller.confirm()` before you stop on purpose.

**Webhook.** Give `set_webhook` a `secret_token`, and check it on every call:

```blood
let update = telegram.Update.from_webhook(req.body_bytes(), req.header("X-Telegram-Bot-Api-Secret-Token"), secret)?
```

A kind of update, button or member that is newer than this library arrives as `.Unknown` with its JSON. It never breaks the rest.

## Errors

Every call fails with `telegram.Error`:

- `.Api { code, description, retry_after, migrate_to_chat_id }`: Telegram said no.
- `.Http { detail }`: no answer came. The call may still have reached Telegram.
- `.Decode { detail }`: the answer made no sense.

`e.is_temporary()` says whether to try again. The library repeats nothing but polling by itself, because a message could go out twice. The bot's token never appears in an error.

## Testing your bot

Every call goes through `http.Client`, so its stub is all you need:

```blood
test "greets" {
    provide { http.Client.Stub(.empty()) } {
        http.ClientStubCtrl.on_post("/bot1:a/sendMessage", 200, r#"{"ok":true,"result":{"message_id":1,"date":1,"chat":{"id":42,"type":"private"}}}"#)
        greet(telegram.Bot.new("1:a"), 42)?
        assert http.ClientStubCtrl.request_count() == 1
    }
}
```

## Your own Bot API server

`telegram.Bot.new(token, "http://localhost:8081")`. `http.Client.Host` refuses plain HTTP and local addresses, so provide the client yourself:

```blood
provide { std.sys.Host, std.tasks.PoolTasks, http.DnsLookup, http.Client.Reactor(http.ClientReactorConfig { allow_http: true, allow_private_ips: true }) } { .. }
```

## Moving to a newer Bot API

`types.blood` and `methods.blood` are generated. Set `SPEC_COMMIT` in [`tools/generate.py`](tools/generate.py) to a newer commit of [telegram-bot-api-spec](https://github.com/PaulSonOfLars/telegram-bot-api-spec), then:

```sh
python tools/generate.py
blood check && blood test
```

## Limits

- `blood test` checks the library offline, and it has been run against a local stand-in for the Bot API: polling, albums, uploads and downloads of several megabytes. With Telegram itself, only its refusal of a wrong token has been tried so far.
- Only the Bot API. It doesn't speak MTProto, so it can't act as a user.
- There is no router or dialogue state: you match on the update yourself.

Not affiliated with Telegram.

More for Blood: [libphonenumber.blood](https://github.com/distortriver/libphonenumber.blood), phone numbers · [html-sanitizer.blood](https://github.com/distortriver/html-sanitizer.blood), cleaning untrusted HTML.

## License

[MIT](LICENSE). The API's names and documentation come from Telegram, by way of [telegram-bot-api-spec](https://github.com/PaulSonOfLars/telegram-bot-api-spec) (MIT).
