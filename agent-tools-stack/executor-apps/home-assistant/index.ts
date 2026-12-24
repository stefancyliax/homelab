import {
  bearer,
  defineApp,
  defineProvider,
  object,
  router,
  secrets,
  string,
  toolAnnotations,
  withApprovals,
} from "apps";
import { mcpHealth, mcpRouter } from "apps/mcp";
import { always } from "apps/operations/approval";

// Home Assistant native Model Context Protocol Server (/api/mcp),
// proxied over HTTPS by Caddy on infra-node to the HAOS VM (10.1.23.162:8123).
const MCP_URL = "https://homeassistant.home.stefancyliax.de/api/mcp";

const homeAssistant = defineProvider({
  name: "Home Assistant",
  hosts: ["homeassistant.home.stefancyliax.de"],
  auth: {
    token: secrets({
      label: "Long-Lived Access Token",
      guide: `
        Create a dedicated long-lived access token in Home Assistant for Executor's
        Model Context Protocol Server (\`/api/mcp\`) integration. Home Assistant shows
        the token only once, so copy it before closing the dialog.
      `,
      fields: object({
        token: string({
          title: "Long-Lived Access Token",
          description:
            "Create one in [Home Assistant Security settings](https://homeassistant.home.stefancyliax.de/profile/security) under **Long-lived access tokens**.",
          minLength: 1,
        }),
      }),
      request: ({ token }) => bearer(token),
    }),
  },
  health: (check) =>
    mcpHealth(check, {
      url: MCP_URL,
      headers: check.account.headers(),
    }),
});

const requirements = { app: { accounts: { homeAssistant } } };

export default defineApp(requirements, async ({ app, cache, signal }) => {
  const account = app.accounts.homeAssistant;
  return {
    tools: router(
      withApprovals(
        await mcpRouter(
          {
            url: MCP_URL,
            account,
            headers: account.headers(),
            cache,
            signal,
          },
          {
            homeassistant__GetLiveContext: "query",
            llm__GetDateTime: "query",
            todo__get_items: "query",
          },
        ),
        (tool) => (toolAnnotations(tool)?.destructiveHint === true ? always() : undefined),
      ),
      {
        title: "Home Assistant",
        description:
          "Home Assistant Model Context Protocol Server (https://homeassistant.home.stefancyliax.de/api/mcp) for querying live smart home state, controlling devices, and managing to-do lists.",
      },
    ),
  };
});
