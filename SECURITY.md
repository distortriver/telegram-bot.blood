# Security

Please report a vulnerability [privately](https://github.com/distortriver/telegram-bot.blood/security/advisories/new), not in a public issue.
Examples are a bot token that ends up in an error or a log, a webhook that accepts a request without its secret,
and an update that crashes the bot.

Fixes go into the latest release. Blood is pre-alpha, and its TLS, which this library uses, has not been audited: report problems in it to
[Blood](https://github.com/anomalyco/blood) itself.
