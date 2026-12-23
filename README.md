# Bolt for Python Template App

This is a generic Bolt for Python template app used to build out Slack apps.

## Setup

Before getting started, make sure you have a development workspace where you have permissions to install apps. If you don't have one setup, go ahead and [create one](https://slack.com/create).

### Developer Program

Join the [Slack Developer Program](https://api.slack.com/developer-program) for exclusive access to sandbox environments for building and testing your apps, tooling, and resources created to help you build and grow.

### Claude Code, Codex, Cursor, and Other Coding Agents

Install the [Slack MCP and Skills Plugin](https://docs.slack.dev/ai/slack-skills-plugin/) so your coding agent can create, run, and deploy Slack apps, look up Web API methods and scopes, and build Block Kit without guessing.

`.github/workflows/agent-skills.yml` checks daily for a new [release](https://github.com/slackapi/slack-skills-plugin/releases) of the agent skills in `skills-lock.json` and opens a pull request when they change. To let it open pull requests in your own repository, turn on **Allow GitHub Actions to create and approve pull requests** in **Settings > Actions > General**.

#### Claude Code

Run this in a Claude Code session:

```
/plugin marketplace add slackapi/slack-skills-plugin
/plugin install slack@slack
```

**Enable auto-updates**: `/plugin` > Marketplaces > `slack` > Enable auto-update.

#### Codex

Run this in your terminal:

```sh
codex plugin marketplace add slackapi/slack-skills-plugin
codex plugin add slack@slack
```

#### Cursor

Run this in a Cursor Agent chat:

```
/add-plugin slack
```

#### Other agents

Install the skills with `npx skills`, using your [agent's identifier](https://github.com/vercel-labs/skills#supported-agents):

```sh
npx skills add slackapi/slack-skills-plugin -y -a <agent>

# For example, OpenCode
npx skills add slackapi/slack-skills-plugin -y -a opencode
```

## Installation

<details><summary><strong>Using Slack CLI</strong></summary>

Install the latest version of the Slack CLI for your operating system:

- [Slack CLI for macOS & Linux](https://docs.slack.dev/tools/slack-cli/guides/installing-the-slack-cli-for-mac-and-linux/)
- [Slack CLI for Windows](https://docs.slack.dev/tools/slack-cli/guides/installing-the-slack-cli-for-windows/)

You'll also need to log in if this is your first time using the Slack CLI.

```sh
slack login
```

#### Initializing the project

```sh
slack create my-bolt-python-app --template slack-samples/bolt-python-starter-template
cd my-bolt-python-app
```

After cloning, you're all set to start developing!

</details>

<details><summary><strong>Using Terminal</strong></summary>

#### Create Your Slack App

1. Open [https://api.slack.com/apps/new](https://api.slack.com/apps/new) and choose "From an app manifest"
2. Choose the workspace you want to install the application to
3. Copy the contents of [manifest.json](./manifest.json) into the text box that says `*Paste your manifest code here*` (within the JSON tab) and click *Next*
4. Review the configuration and click *Create*
5. Click *Install to Workspace* and *Allow* on the screen that follows. You'll then be redirected to the App Configuration dashboard.

#### Environment Variables

Before you can run the app, you'll need to store some environment variables.

1. Open your apps configuration page from [this list](https://api.slack.com/apps), click **OAuth & Permissions** in the left hand menu, then copy the Bot User OAuth Token. You will store this in your environment as `SLACK_BOT_TOKEN`.
2. Click **Basic Information** from the left hand menu and follow the steps in the App-Level Tokens section to create an app-level token with the `connections:write` scope. Copy this token. You will store this in your environment as `SLACK_APP_TOKEN`.

```zsh
# Replace with your app token and bot token
export SLACK_BOT_TOKEN=<your-bot-token>
export SLACK_APP_TOKEN=<your-app-token>
```

#### Initializing the project

```sh
git clone https://github.com/slack-samples/bolt-python-starter-template.git my-bolt-python-app
cd my-bolt-python-app
```

#### Setup your python virtual environment

```sh
python3 -m venv .venv
source .venv/bin/activate  # for Windows OS, .\.venv\Scripts\Activate instead should work
```

#### Install dependencies

```sh
pip install -e ".[dev]"
```

</details>

## Slack bridge

`bridge.py` connects Slack to Claude Code and posts two daily messages: the literature digest and a list of open peer-reviewer calls. Copy `.env.example` to `.env`, which Git ignores, and fill in your settings:

```sh
SLACK_BOT_TOKEN=<your-bot-token>
SLACK_APP_TOKEN=<your-app-token>
# Your Slack user ID: only this person can use the bot
SLACK_OWNER_ID=<your-slack-user-id>
# Optional: channel or user ID for the digest until `!digest` is used (default: the owner's DM) and local send time (default: 07:00)
DIGEST_CHANNEL=<channel-or-user-id>
DIGEST_TIME=07:00
# Optional: channel for the reviewer calls (default: #review-opportunity)
REVIEW_CHANNEL=<channel-name-or-id>
# Optional: channel ID that receives the PDFs of the digest papers
LITERATURE_CHANNEL=<channel-id>
# Optional: folder for the saved PDFs (default: Literature in your user folder)
LITERATURE_DIR=<folder>
```

Copy `digest_prompt.example.md` to `digest_prompt.md` and `review_prompt.example.md` to `review_prompt.md`, then replace the `<...>` parts. Git ignores your copies.

Start it with `.venv/Scripts/python.exe bridge.py`. Send `!digest` in a channel to post a digest there and make it the channel for the daily one. The digest is only sent while the bridge is running. If it starts after the send time, that day's digest is sent right away.

The reviewer calls go out at the same time as the digest, always to `REVIEW_CHANNEL`. The bot must be a member of that channel. Edit `digest_prompt.md` or `review_prompt.md` to change what each message looks for; changes apply to the next message without a restart.

After each digest, the bridge saves the papers' PDFs to `<LITERATURE_DIR>/<date>/` and sends them to `LITERATURE_CHANNEL` as one message. Only free copies can be saved (arXiv and open-access journals). Papers without one are listed in the digest channel. Sending needs the `files:write` permission from `manifest.json`.

Replies longer than one Slack message are split. Attachments can't be read yet, only the text next to them. Threads and waiting plans are kept in `logs/sessions.json`, so they survive a restart, and `logs/bridge.log` has a timestamped log. The bridge messages you when it is online and updates its Home tab. Only one bridge can run at a time.

### Approvals

You approve each plan once. While Claude carries it out, the bridge asks again in Slack only before:

- deleting files, including through Python or a script
- changing anything outside the thread's own folder, or the approval settings
- `git push` and `git reset`
- installing or uninstalling software, or downloading files
- using administrator rights

No answer within 3 minutes counts as a refusal. The rules are in `approval_rules.py`. They read commands and the scripts those commands start, but not code that a script imports or that tests run.

## Development

### Starting the app

#### Slack CLI

```sh
slack run
```

#### Terminal

```sh
python3 app.py
```

### Linting

```zsh
# Run ruff from root directory for linting
ruff check

# Run ruff from root directory for code formatting
ruff format
```

### Testing

```zsh
# Run pytest from root directory for unit testing
pytest .
```

## Project Structure

### `manifest.json`

`manifest.json` is a configuration for Slack apps. With a manifest, you can create an app with a pre-defined configuration, or adjust the configuration of an existing app.

### `app.py`

`app.py` is the entry point for the application and is the file you'll run to start the server. This project aims to keep this file as thin as possible, primarily using it as a way to route inbound requests.

### `/listeners`

Every incoming request is routed to a "listener". Inside this directory, we group each listener based on the Slack Platform feature used, so `/listeners/shortcuts` handles incoming [Shortcuts](https://docs.slack.dev/interactivity/implementing-shortcuts/) requests, `/listeners/views` handles [View submissions](https://api.slack.com/reference/interaction-payloads/views#view_submission) and so on.

## App Distribution / OAuth

Only implement OAuth if you plan to distribute your application across multiple workspaces. A separate `app_oauth.py` file can be found with relevant OAuth settings.

When using OAuth, Slack requires a public URL where it can send requests. In this template app, we've used [`ngrok`](https://ngrok.com/download). Checkout [this guide](https://ngrok.com/docs#getting-started-expose) for setting it up.

Start `ngrok` to access the app on an external network and create a redirect URL for OAuth.

```
ngrok http 3000
```

This output should include a forwarding address for `http` and `https` (we'll use `https`). It should look something like the following:

```
Forwarding   https://3cb89939.ngrok.io -> http://localhost:3000
```

Navigate to **OAuth & Permissions** in your app configuration and click **Add a Redirect URL**. The redirect URL should be set to your `ngrok` forwarding address with the `slack/oauth_redirect` path appended. For example:

```
https://3cb89939.ngrok.io/slack/oauth_redirect
```
