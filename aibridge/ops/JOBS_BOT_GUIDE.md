# Set up your Telegram bot for job hunting (simple instructions)

You will look for work by talking to **your own Telegram bot**: you give it your CV and the kind of job you want, and it
helps you go through offers, prepare your CV and keep track of your applications.

To get it ready, **two things of yours** are needed (the bot's token and your ID). It takes about **5 minutes**, and having Telegram on your phone is enough.

> The bot is **yours only**: it answers only to your ID. If someone else finds it, it does not reply to them.

---

## Step 1 · Create your bot

1. In Telegram open <https://t.me/BotFather> (or search for **@BotFather**, the one with the blue check mark).
2. Tap **Start** and type `/newbot`.
3. It asks for the bot's **name**. It is the one you will see in your chat list; use any you like, for example `My job finder`.
4. Then it asks for the bot's **username**. It has to be unique, without spaces or accented letters, and **end in `bot`**, for example `my_jobs_2026_bot`. If it is already taken it tells you: try another one.
5. BotFather sends you a message with the **token**. It looks like this:

   ```
   123456789:AA…(about 33 more characters)
   ```

   That is only an example; yours is different. **Copy the whole thing.**

> **The token is your bot's password.** Whoever has it can write as if they were your bot. Do not publish it, do not
> put it in groups and do not show it in screenshots. If it leaks, send `/revoke` to BotFather, choose your bot and it gives you a new one.

## Step 2 · Find your Telegram ID

It is a number (for example `123456789`) by which the bot knows that it is you. **It is not your phone number or your @username.**

1. Open <https://t.me/userinfobot> (or search for **@userinfobot**).
2. Tap **Start**.
3. It replies with a line that says `Id:` and a number. Copy that number.

## Step 3 · Enter the two values (never in a chat)

The token is a password: **do not send it by Telegram, WhatsApp, email or to any group**.

1. Open your Hermes web page (the administrator gives you the address and the password) and go to **Your keys** (it ends in `/keys/`).
2. Find the **Telegram** card, paste the **token** from step 1 and your **ID** from step 2, and tap **Validate and save**.
3. If you do not have that page yet, ask the administrator how to hand over the values safely: they enter them on their server by typing them into a hidden field, so they do not stay in any chat.

## Step 4 · Try it

1. Open your bot in Telegram (the link is `https://t.me/` followed by the username you chose in step 1).
2. Tap **Start** and type "Hello".
3. The first time it will ask you a few questions (your CV, which positions you are looking for, in what area, what salary you expect). Answer them one at a time; with that it builds your profile.

---

## Your own key (whenever you want)

If your administrator lent you a **shared trial key**, it has a limited allowance: it is good for getting started. So as not to depend on it (2 minutes per key, free and with no card), it is worth getting your own:

1. Open your Hermes web page and go to **Your keys**.
2. Choose **OpenRouter** or **free DeepSeek (Token Harbor)**, tap **Get the key ↗**, create the account, copy the key and paste it in the field. It is tested right away.
3. If you want it to understand your **voice notes**, add the **Groq** one too.

Keys go **only on that page**, never through Telegram. The bot will remind you of this in its first message.

---

## What you need to know

- **The first message can take half a minute, or a couple of minutes if the server is busy.** When you have not used it for a while, the assistant "sleeps" to save resources and wakes up with your message. There is no need to write again: the message is not lost.
- **You can write to it whenever you want**, with text, photos or files (for example your CV as a PDF or a screenshot of a job offer).
- **To stop a long answer**, type `/stop`.
- **Daily alerts:** if you want it to tell you on its own when new offers show up, type `/settings alerts` and choose how: `daily` (one a day), `new` (only when there is something) or `off` (none). By default it sends you nothing until you ask.
- What you tell it about your career (CV, salary, and so on) is stored only in your own instance.

## If something does not work

| What happened | What to do |
|---|---|
| BotFather does not accept the username | It is taken or does not end in `bot`. Try another one. |
| The bot does not answer after 3 or 4 minutes | Write to it again. If it stays the same, tell us. |
| The bot never answers | The most common cause is a wrong ID. Repeat step 2 and enter again the number that **@userinfobot** gave you. |
| I sent the token to a chat or group by mistake | Send `/revoke` to BotFather, choose your bot and enter the new token on the page (step 3). |
| I want to change its name or picture | In BotFather: `/setname` and `/setuserpic`. It does not affect anything else. |
