# How to connect Hermes to Telegram (simple instructions)

Once it is connected you can write to Hermes right in Telegram: with text, voice notes, photos and files, from your phone and from anywhere. It is the same Hermes as in the web chat, with the same memory and the same files.

You need about **5 minutes** and the Telegram app. You create **your own bot**, then paste its **token** and **your Telegram ID** on the "Your keys" page. You do not need to ask anyone.

> The bot will be **yours only**: Hermes answers only to your ID. It will not answer other people, even if they find the bot.

---

## Step 1 · Create a bot

1. In Telegram open <https://t.me/BotFather> (or search for **@BotFather** with the blue check mark).
2. Tap **Start** and send the command `/newbot`.
3. It asks for the bot's **name**. This is the title in your chat list, anything you like, for example `My Hermes`.
4. Then it asks for the bot's **username**. It must be unique, written in Latin letters and **end in `bot`**, for example `my_hermes_bot`. If the name is taken, BotFather says so; try another one.
5. BotFather sends a message with the **token**. It looks like this:

   ```
   123456789:AA…(about 33 more characters)
   ```

   This is an example, yours will be different. Copy the whole thing.

> **The token is your bot's password.** Whoever has it can write in the bot's name. Do not publish it, do not send it to groups and do not show it in screenshots. If the token leaks by accident, send `/revoke` to BotFather, choose the bot, and it will issue a new one (the old one stops working).

## Step 2 · Find your Telegram ID

It is a number (for example `123456789`) by which Hermes knows that it is you who is writing. It is not your phone number or your `@username`.

1. Open <https://t.me/userinfobot> (or search for **@userinfobot**).
2. Tap **Start**.
3. It replies with a message that has a line `Id:` with a number. Copy that number.

## Step 3 · Paste the token and the ID on the "Your keys" page

1. In your web chat open **Your keys** (the address ends in `/keys/`).
2. Find the **Telegram** card (it is right under the "Model in use" block).
3. Paste the **token** from step 1 and the **ID** from step 2 and tap **Validate and save**.

The page checks the token with Telegram by itself. If everything is right, it says "Done: your bot is @…", and Hermes restarts for a few seconds to connect. If it is answering one of your messages at that moment, it connects a little later, after the answer.

> The token is stored only in your Hermes. Do not send it in the chat with Hermes or to anyone else.

**No web page?** If you only use Telegram you have no "Your keys" page. Do not send the token anywhere: tell the administrator that you have it (and your ID), and arrange how to hand it over. They type it into a hidden field on their server, so it never goes through a chat, an email or a group.

## Step 4 · Open the bot and write to it

1. Open your bot in Telegram (the link is `https://t.me/<username>`, with the username you chose in step 1).
2. Tap **Start** and write something, for example "Hello".

If Hermes answers, everything works.

---

## What you need to know

- **The first answer may not arrive right away.** When you have not written for a long time, Hermes "sleeps" to save resources and wakes up with your message. This takes up to a couple of minutes. After that it answers as usual. There is no need to write again: the message will not be lost.
- **You can write while it is answering.** Everything you add reaches it right away. To stop an answer: the `/stop` command.
- **Voice notes** are understood if a free **Groq** key has been added under **Your keys** (`/keys/` in your web interface).
- **Large files and long answers.** A very long answer arrives as a file (`reply.md`) with the beginning of the text in the message.
- **Confirmations.** If Hermes is about to do something important, it asks you right in Telegram. Answer, and it goes on.

## If something does not work

| What happened | What to do |
|---|---|
| BotFather does not accept the username | It is taken or does not end in `bot`. Think of another one. |
| The bot is silent for more than 3-4 minutes | Write again. If that does not help, open "Your keys": the Telegram card should say "connected (@your_bot)". If it does not, repeat step 3. |
| The page saved, but the bot does not react at all | Most often the wrong ID was entered: Hermes silently ignores everyone except your ID. Tap "Disconnect Telegram", repeat step 2 and paste the number from the **@userinfobot** reply. |
| The token leaked | `/revoke` in BotFather, then "Disconnect Telegram" on the page and step 3 again with the new token. |
| The page says the token is not recognised | Copy the whole token from BotFather again (digits, colon, letters). If you did `/revoke`, the old token no longer works. |
| I want to change the bot's name or picture | In BotFather: `/setname`, `/setuserpic`. It does not affect Hermes. |

---

AI keys (model and voice notes): `KEYS_GUIDE.md`.
