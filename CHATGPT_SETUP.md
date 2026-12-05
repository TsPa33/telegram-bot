# Підключення MCP до ChatGPT

## Auth0

1. Створіть окремий Auth0 API із RS256. Його Identifier має точно дорівнювати `https://<bridge-domain>/mcp`. Додайте permission `bridge:read`. Для REST керування за потреби створіть окремі permissions `bridge:coordinate` і `bridge:admin`, доступні лише призначеним ролям окремого management-клієнта.
2. Увімкніть у tenant **Resource Parameter Compatibility Profile**, щоб параметр OAuth `resource` став аудиторією API. Перевірте, що OIDC discovery для `BRIDGE_OAUTH_ISSUER` публікує issuer, authorization endpoint, token endpoint, JWKS та PKCE `S256`.
3. Створіть окремий Auth0-застосунок для ChatGPT з **Authorization Code** та PKCE `S256`. Для predefined OAuth client використайте ID цього застосунку. Якщо обираєте public client, його token endpoint auth method має бути `none`. Для confidential client вводьте секрет лише в налаштуваннях підключення ChatGPT з методом, який рекламує discovery. Для Auth0 API дозвольте user-delegated access цьому клієнту і надайте permission `bridge:read` призначеному користувачу.
4. Внесіть client ID у `BRIDGE_READ_CLIENT_IDS`. Внесіть Auth0 `user_id` потрібного користувача як `sub` у `BRIDGE_MEMBERS_JSON`. Приклад `{"auth0|USER_ID":{"carpot":"reader"}}`. `BRIDGE_OAUTH_ISSUER` має точно збігатися з issuer Auth0, включно із завершальним `/`. Внесіть лише новий застосунок і фактичних користувачів Bridge.

[Auth0 Resource Parameter Compatibility Profile](https://support.auth0.com/center/s/article/mcp-audience-error-with-auth0) · [OpenAI OAuth requirements](https://developers.openai.com/plugins/build/auth)

Для тривалого підключення увімкніть **Allow Offline Access** для окремого API і **Refresh Token grant** для застосунку. Перевірте наявність `offline_access` у discovery й надішліть цей scope, якщо ChatGPT показує поле scopes. Так ChatGPT зможе оновлювати короткоживучі access tokens. [OpenAI про refresh tokens](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt)

## ChatGPT

1. У ChatGPT web відкрийте **Plugins → + → Add custom MCP server** у робочому просторі з дозволом на власні MCP. Введіть ім’я **CarPot Agent Bridge**, URL `https://<bridge-domain>/mcp` та OAuth із predefined client ID. Оберіть `bridge:read`, якщо інтерфейс просить scope. У старому інтерфейсі цей самий крок доступний через **Apps → Create**.
2. Підтвердьте створення підключення в ChatGPT та скопіюйте **точний Redirect URL**, який показує сторінка управління підключенням, у **Allowed Callback URLs** нового Auth0-застосунку. ChatGPT може показати стабільний `https://chatgpt.com/connector_platform_oauth_redirect` або URL із callback ID відповідно до можливостей issuer. Дозвольте саме показаний URL і завершіть вхід через Auth0.
3. Увімкніть app у новому чаті. Попросіть викликати `get_system_health` і `get_agent_status` з `project=carpot`. Порожній список до реєстрації агента є очікуваним результатом. Після першої реальної сесії перевірте `list_sessions`, `get_current_task` і `get_latest_report`.
4. Для перевірки свідчень попросіть звірити SHA з `get_project_checkpoint` через GitHub MCP, а CI й розгортання через GitHub і Railway MCP. Локальний SHA може ще не бути доступним у GitHub.

[Підключення custom MCP в ChatGPT](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt) · [OAuth callback та scopes](https://developers.openai.com/plugins/build/auth)

Якщо з’являється `401 invalid_token`, перевірте `iss`, `aud`, точний домен та RFC 8707 у Auth0. Для `403` перевірте дозволений client ID, scope та проєкт відповідного `sub`. Успішний вхід в Auth0 окремо від виклику MCP не підтверджує готовність конектора.
