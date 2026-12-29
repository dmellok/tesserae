# Sketch a dashboard

Open **Dashboards → Sketch** to try a layout before you connect a display.
You can also open Sketch in the grid editor. It starts a new dashboard at
the current display size and leaves the open dashboard alone.

![Sketch showing a sample weather report, clock and agenda before the next edit](../screenshots/tour/sketch.png)

## Floating chat

Choose **Enable chat** in the setup wizard’s **Assistant** step or on the **Agent** page. Chat starts off in every browser. Connecting Claude, Codex or another app through MCP lets that app use Tesserae. It does not enable chat or provide a model for it.

**Tess** is the default companion. Use **Preview expression** to try Tess’s reactions. Turn on **Cat ears and tail** for this browser. Both options leave the chat provider and replies unchanged. Select **Open chat** and try “Weather and clock”, followed by “Add my calendar”. The preview uses sample data. **Save new dashboard** creates a separate dashboard without assigning any displays. Open it to configure widgets or send it.

- **Local commands** match English widget names and layout instructions on your server.
- **OpenAI** starts with GPT-4.1 mini. You can also choose GPT-5.4 mini in this browser. Select **Test OpenAI chat** to check a saved or shared key. For a dedicated key, choose **Test chat and save**. Each test sends a short sample to the Responses API and may incur a charge. It excludes chat history and dashboard data. Other admins on the same server can use the saved key.
- **Anthropic (Claude)** uses Claude Haiku 5.5. Enter your Anthropic API key and select **Verify and save**. Tesserae checks model access before saving the key for admins on this server. This works independently of Claude’s MCP connection.
- **Home Assistant AI Task** lets you choose a text task from your connected Home Assistant instance.

Tess answers “How do I pair a display?” locally with any provider.

AI requests include your message, up to eight recent messages and replies, the draft, display dimensions and available widget names. Provider charges may apply. Keep credentials and private details out of chat. Switching providers, starting a new chat or leaving the page clears the conversation.

To disable chat in this browser, select **Turn off chat** on the Agent page. To remove a dedicated chat key from the server, choose its provider and select **Remove chat key**. Other providers keep their keys.

## Use MCP tools in chat

1. Open Tess’s settings and connect **OpenAI** or **Anthropic (Claude)**. If **MCP tools** is disabled, enable MCP under **Settings → System**.
2. Under **MCP tools**, select an existing token or **Create a token for Tess**. Tesserae stores the token on the server. Selecting it enables tools for this provider in this browser session. Changing tool access clears the conversation.
3. Try “List my displays” or “Find my Kitchen canvas and show me a preview”. You can inspect and edit canvas dashboards, preview native screens, manage schedules and send dashboards to displays.

With tools on, the provider can receive live data, device details, dashboard contents and preview images. Each step may require another API call. Tess runs reads automatically. By default you review each write, including a send, deletion or paid background generation. **Approve once** applies only to the displayed arguments. Cancelling stops the request and leaves completed steps in place. Requests allow up to 12 tools. Pending steps expire after five minutes.

For hands-free work, turn on **Auto-approve all** at the top of chat and select **Allow all for this chat**. This includes pending and future actions, even deletes, sends and paid actions. The chat log marks automatic approvals. Switch it off to review the next change. An action already running can finish. Starting a new chat, closing the chat window or reloading resets auto-approve.

Choose **Off · Drafts only** to return to the sample dashboard workflow. Revoke a dedicated token on the Agent page when you no longer need it. The external bridge’s local file shortcuts are unavailable in chat. Supply native scenes inline.

## Start with a few words

1. Type **Weather, clock and agenda** and choose **Preview**. Or try **Morning**, **Home** or **Commute**.
2. Ask for **Make the clock larger and add sunrise**. You can also click a widget name beneath the preview to feature it, or use **×** to remove it.
3. Try **Dark grid** or change the style, colour and display size yourself. **Undo** steps back through up to 20 changes in this tab.
4. Give it a name and choose **Create dashboard**. This opens an editable grid with no linked displays or schedules. Configure any data sources, check the preview, then choose where to send it.

Sketch starts with sample data. **Use live data** asks the widgets to use their configured sources. Some need a location, a calendar or other settings first. Samples are never saved as your data.

Local mode recognises English widget names and keywords. A list of names replaces the selection. Use **add**, **remove** or **make … larger** to revise it. Choose **Add widget** to see which of the supported widgets are enabled. Each sketch holds up to six different widgets.

## Connect Home Assistant

With Home Assistant connected, open **Home Assistant entities** to choose up to eight readings for the Home status widget. Search by name or entity ID. These choices stay out of the AI request.

For free-form requests, set up a [Home Assistant AI Task](https://www.home-assistant.io/integrations/ai_task/) that can generate data. Reload Tesserae and select the task in place of **Local · keywords**. Try asking for a bedside display that will tell you whether to take an umbrella tomorrow.

Each AI preview sends your request, display dimensions, available widget names and current layout choices to the provider configured in Home Assistant. Anything you type goes with the request. Provider charges may apply. Sketch leaves out entity selections, readings and widget settings. The model chooses widgets and presentation from a fixed list. It cannot save, push a display or run a device action.

Use the layout controls or **Undo** to refine a suggestion without another AI request. You can switch back to local mode at any time.
