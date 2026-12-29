# Build with Tess

Tess creates **Canvas dashboards** for displays and **native LVGL scenes** for control panels.

## Enable chat

Choose **Enable chat** in the setup wizard’s **Assistant** step or on the **Agent** page. Chat starts off in every browser. Choose a provider before starting a conversation. If this browser previously used local commands, Tess opens provider setup. Connecting Claude, Codex or another app through MCP lets that app use Tesserae. It does not enable chat or provide a model for it.

**Tess** is the default companion. Tess reacts automatically as you type, wait for a reply or review a change. Turn on **Cat ears and whiskers** to give Tess a cat face in this browser. On phones, tap Tess in the header to chat. Close the conversation to return to the bottom navigation. With tools off, select **Open chat** and try “Weather and clock”, followed by “Add my calendar”. The preview uses sample data. **Save to Canvas** creates a new dashboard with separately editable elements. Canvas opens under the chat so you can move or configure them. Saving leaves your displays unchanged.

- **OpenAI** starts with GPT-4.1 mini. Under **OpenAI model**, you can also choose GPT-5.4 mini or [GPT-6.3 Astra](https://developers.openai.com/api/docs/models/gpt-6.3-astra). Tess remembers the choice in this browser for both Canvas drafts and MCP tools. Astra costs more per token and requires access on your OpenAI API project. Select **Test OpenAI chat** to check a saved or shared key. For a dedicated key, choose **Test chat and save**. Each test sends a short sample to the Responses API and may incur a charge. It excludes chat history and dashboard data. Other admins on the same server can use the saved key.
- **Anthropic (Claude)** lets you choose from the [models available to your API key](https://platform.claude.com/docs/en/api/models/list), including Claude Fable when available. Enter the key and select **Verify and save** to load the list without generating a reply. Pick a **Claude model** for this browser. Tess starts with Claude Haiku 5.5 when available. If the selected model is unavailable, choose another. Other admins on this server can use the saved key. This works independently of Claude’s MCP connection.
- **Local model** connects to [a server you run](#connect-a-local-model), including Ollama, LM Studio and llama.cpp. You can use it without an OpenAI or Anthropic key.
- **Home Assistant AI Task** lets you choose a text task from your connected Home Assistant instance.

Replies support Markdown headings, emphasis, lists, tables, links and code. Use **Expand preview** on a diagram or code block for a larger view. **Copy to clipboard** copies the source. If the browser restricts clipboard access, use the highlighted text to copy manually.

The “How do I pair a display?” shortcut shows USB setup instructions without sending the question to a provider.

AI requests include your message, up to eight recent messages and replies, the draft, display dimensions and available widget names. Provider charges may apply. Keep credentials and private details out of chat. Switching providers, starting a new chat or leaving the page clears the conversation.

To disable chat in this browser, select **Turn off chat** on the Agent page. To remove a dedicated chat key from the server, choose its provider and select **Remove chat key**. Other providers keep their keys.

## Connect a local model

1. Start your model server and install a chat model that supports structured JSON output.
2. In Tess settings, choose **Chat provider → Local model (Ollama, LM Studio)**. Pick your server from the list and check the address.
3. Enter a key only if your local server requires one. Select **Connect and save**, then choose a **Local chat model**. Other Tesserae admins can use the same server connection. Each browser remembers its model.
4. Select **Test chat**. Tess requests a sample structured reply without your chat history, displays or dashboard data. Once it succeeds, try “Make a dashboard with the time and weather”.

| Server | Address on the same host |
| --- | --- |
| [Ollama](https://docs.ollama.com/api/openai-compatibility) | `http://127.0.0.1:11434` |
| [LM Studio](https://lmstudio.ai/docs/developer/openai-compat) | `http://127.0.0.1:1234` |
| [llama.cpp](https://github.com/ggml-org/llama.cpp/tree/master/tools/server) | `http://127.0.0.1:8080` |

Tesserae Server makes the connection. In Docker or a Home Assistant add-on, `127.0.0.1` points inside the container. Use a Docker service name on a shared network, `host.docker.internal` where available, or the model host’s private LAN address. Keep access restricted to trusted devices. Use HTTPS with a trusted certificate when sending a key over the network.

Other compatible servers need `GET /v1/models` and `POST /v1/chat/completions` with JSON schema support. Enter the server address with or without `/v1`. Tess checks for loopback or private LAN addresses on each request and rejects redirects. Choose a model that runs locally and check your server’s forwarding settings. A local endpoint can still proxy a remote provider.

Use **Refresh models** after installing a model. **Disconnect server** removes the shared connection and its key and invalidates pending local tool approvals. Switching to a different chat provider keeps the local connection saved.

For MCP, choose a model with function calling and enough context for the tool descriptions and results. Ask “List my displays” to check it. Tess handles one tool action per turn. Preview images appear in chat and the model receives text results. For image attachments, choose a vision model.

## Start from an illustrated dashboard

Open Tess and choose **Explore e-ink designs**. You can also open the gallery from provider setup without adding an API key. Choose a design, compare both versions, then select **Open a copy in Canvas**. Each copy has its own background image, editable text and chart bars. The readings are samples. Nothing is sent to a display.

| Design | Versions | Canvas |
| --- | --- | --- |
| Fuji light | Dawn and dusk | 800 × 480 |
| Snow report | Morning and late run | 800 × 480 |
| Citrus grove | Dry soil and watered | 800 × 480 |
| Solar house | Charging and battery | 480 × 800 |

To personalise a copy, enable MCP tools and keep the Canvas open. For example, ask “Keep the Fuji illustration. Replace the sample sunrise time with sunrise for my location. Check which weather data is available before changing the chart.”

## Guide a design

Type an idea and select **Guide my design**. Tess can also start with questions for a broad request or a first message with references. OpenAI, Anthropic and local models can tailor up to three questions to the design. Home Assistant AI Tasks use a standard set of questions. Choose an option or type your own answer. You can go back to change a choice or skip a question. **Send answers** gives Tess the brief. Design choices do not approve tools.

With OpenAI, Anthropic or a local vision model, use the image button, paste into the message field or drop up to three PNG, JPEG or WebP files into chat. Each file can be up to 12 MB. Remove a reference by selecting its thumbnail. Tess resizes images to at most 1280 pixels on the longest side and removes metadata. Visible details such as names and addresses are still in the image. Crop out anything private first.

Sending the request shares the images with the selected provider. A guided request uses them again with the answers and during related tool calls, which can increase costs. Later chat messages include the text history only. References are design guidance and do not become dashboard assets.

## Give Tess more room

On desktop, drag the top left corner to resize Tess. Double-click to reset the size. You can also focus the handle and use the arrow keys or Enter. **Pop out Tess** moves the conversation to its own window. Keep the original tab open for Canvas and tool requests. Close the extra window to dock Tess again.

## Use MCP tools in chat

1. Open Tess’s settings and connect **Local model**, **OpenAI** or **Anthropic (Claude)**. If **MCP tools** is disabled, enable MCP under **Settings → System**.
2. Under **MCP tools**, select an existing token or **Create a token for Tess**. Tesserae stores the token on the server. Selecting it enables tools for this provider in this browser session. Changing tool access clears the conversation.
3. Try “List my displays” or “Find my Kitchen canvas and show me a preview”. You can inspect and edit canvas dashboards, preview native screens, manage schedules and send dashboards to displays.

With tools on, the provider can receive live data, device details, dashboard contents and preview images. Each step may require another API call. Tess runs reads automatically. By default you review each write, including a send, deletion or paid background generation. **Approve once** applies only to the displayed arguments. Cancelling stops the request and leaves completed steps in place. There is no fixed number of tool calls per request. Choose **Stop after this step** to end a run. Pending steps expire after five minutes. Provider limits and the server’s conversation size limit still apply.

For hands-free work, turn on **Auto-approve all** at the top of chat and select **Allow all for this chat**. This includes pending and future actions, even deletes, sends and paid actions. The chat log marks automatic approvals. Switch it off to review the next change. An action already running can finish. Starting a new chat, closing the chat window or reloading resets auto-approve.

Choose **Off · Canvas drafts** to return to the sample dashboard workflow. Revoke a dedicated token on the Agent page when you no longer need it. The external bridge’s local file shortcuts are unavailable in chat. Supply native scenes inline.

## Custom dashboards

For a layout such as “On my E1002, draw a horizon with the sun following the time of day on the left. Put the weather at top right and today’s agenda below it”, connect MCP tools. Tess can check the panel dimensions, inspect data sources and render a preview. When Tess creates or edits a dashboard, Canvas opens in the same tab. Watch the changes behind the chat and keep talking to Tess. With MCP tools enabled, Tess includes the open dashboard ID with your request so you can say “move the weather up on this dashboard”.

Use the editor’s back arrow to return to the previous page with the conversation intact. If you’ve turned off agent following, choose **Open in Canvas** in the chat when you’re ready.

The **HTML** element displays static HTML and CSS. For a scene that changes with live data, Tess can use the **Code** element with HTML, CSS, JavaScript and named data sources. It updates when the display refreshes. If chat says **Canvas drafts**, select **Set up MCP tools** when prompted. After choosing a token for the same provider, review the restored request and send it.

## Control panels

Try “Preview a living room control panel with a light switch and a dimmer”. Tess needs a compatible native display and MCP tools. It can preview an LVGL scene before applying it. Saving a native scene can immediately update a connected screen.
