# AdsPower 环境创建

当前实现 AdsPower 本地 V1 API 创建独立浏览器环境、独立代理检测、Playwright 邮箱登录、邀请入口打开、注册资料填写/单次提交、本人主页导航、头像上传保存与核查，以及顺序背景图上传、Save changes 和刷新核查。环境创建返回 `CreatedProfile.environment_id`，邮箱登录可直接使用这个 ID。不带注册参数时仍停在个人资料创建页面；其余资料完善、2FA 创建和任务消费者尚未实现。

接口依据：[New Profile](https://localapi-doc-en.adspower.com/docs/XDhI2D)、[代理配置](https://localapi-doc-en.adspower.com/docs/Lb8pOg)、[指纹配置](https://localapi-doc-en.adspower.com/docs/Awy6Dg)。客户端版本和 API 权限尚未在实际目标机器验证。

支持名称（默认 `new`）、分组 ID（默认 `0` 未分组）、备注和独立的 SOCKS5 主机、整数端口及可选代理账号密码。代理不接受混在一起的 URL；上游数据格式到齐后再做解析适配。当前不允许缺少代理时退回本机直连。

默认使用 SunBrowser/Chromium、Windows 10 随机 UA、自动匹配内核、按代理 IP 设置时区与语言、禁用 WebRTC。具体指纹配置尚待用户提供的实际环境规则确认；这些默认值不代表保证注册成功。

`ProfileSpec.to_payload()` 只做本地校验和构造参数，不联网。`AdsPowerProfileClient.create_profile(spec)` 才会发送一次 `POST /api/v1/user/create`。客户端默认连接 `http://local.adspower.net:50325`，可显式指定地址；API 密钥读取外部 `ADSPOWER_API_KEY` 或构造函数参数。模块导入没有联网或启动副作用。

临时测试在 `profiles.py` 顶部修改 `PROFILE_CONFIG`，每个字段有中文注释。它使用类似 JSON 的 Python 字典格式，代理端口填整数，分组 ID 填数字字符串。默认代理主机留空，必须填写后才能通过校验。本机填写的真实资料不能提交 Git。

邮箱密码使用 `email_password` 字段，`remark` 只填写邮箱地址。创建环境前程序自动将 AdsPower 备注组合为 `邮箱|邮箱密码`，不会把它当成代理密码或通过 AdsPower 的平台账号字段导入。用户另行要求网页注册复用该邮箱密码，见后面的注册说明。字段示例（请在本机自行填写，不提交真实资料）：

```python
"remark": "example@example.test",  # 邮箱地址
"email_password": "",             # 填写邮箱登录密码
```

提供 `email_password` 字段时，密码不能为空或空白字符串，`remark` 不能留空或带 `|`，避免重复拼接旧密码。密码字符原样保留，不打印到校验或创建结果中。旧调用方未提供这个新字段时仍保留原有备注行为；当前顶部模板已经包含新字段，运行校验/创建前需填写。只做 --check-network 不读取或校验邮箱密码。代码修改不会更新此前已创建环境的备注，旧环境可由用户手动修改。

在仓库根目录运行：

```powershell
# 只校验配置，不发送创建请求
.\.venv-webhook\Scripts\python.exe -B -m account_creation.profiles
# 明确创建一个新环境，只发送一次请求
.\.venv-webhook\Scripts\python.exe -B -m account_creation.profiles --create
```

可用 `--base-url` 指定运行机器的 AdsPower API 地址。也可以直接运行 `account_creation/profiles.py`，参数和行为相同。退出码：0 为校验或创建成功，1 为 API 明确拒绝，2 为配置错误，3 为创建结果待核查。

独立网络检测：

```powershell
# 只读取顶部 proxy 字段，检查代理连通和出口 IP；不创建环境
.\.venv-webhook\Scripts\python.exe -B -m account_creation.profiles --check-network
```

该入口不连接 AdsPower，也不要求分组/备注等创建字段有效。它只用指定的 SOCKS5 代理访问 `https://ipwho.is/`，显示出口 IP、国家/区域/城市、可用的经纬度与邮编，以及一次请求的耗时。检测采用 socks5h，在代理端解析目标域名；禁用系统代理/NO_PROXY/netrc，不跟随重定向，保留 HTTPS 证书校验，不自动重试或回退直连。`--check-network` 和 `--create` 互斥，检测通过不会继续创建环境。

网络检测失败退出码为 4。连接超时、HTTP 错误、查询服务限流、无效 JSON 或出口 IP 均不能算检测成功；这些失败不一定说明代理本身失效，也可能是查询服务暂时不可用。出口位置来自 IP 查询数据库，可能与 AdsPower 的查询结果不同；检测成功只说明当时可通过该代理访问查询服务，不代表 Meta/邮箱页面或注册一定成功。

网络检测依赖 PySocks，已加入 requirements-webhook.txt。只调用 `check_network_from_config(config)` 或 `check_proxy_network(proxy)` 也可独立检测；模块导入和默认运行均不发出检测请求。接口依据：[Requests SOCKS 支持](https://requests.readthedocs.io/en/latest/user/advanced/#socks)、[IP 查询 API](https://ipwhois.io/documentation)。

未来 Google Sheets 或其他共享表格的读取适配器，将行数据整理成同样的字典，调用 `create_profile_from_config(config)`；当前临时配置只是默认输入源，不是创建接口的必需依赖。`profile_spec_from_mapping(config)` 在发送请求前复用参数校验，未知字段拒绝以避免拼写错误。当前还没有连接任何共享表格 API；如果接口把端口、分组等字段返回为其他类型，由对应读取适配器明确转换，不隐式猜测。

环境创建接口会在 AdsPower 新建环境，应在用户明确指定运行机器、代理和资料后执行。创建接口本身不打开浏览器、不修改或关闭旧环境、不接入邀请任务；打开及邮箱登录由下面的独立入口处理。

## 打开环境并登录邮箱

用户手动执行以下入口；开发验证只使用虚构资料和拦截网页，不代执行真实登录。

```powershell
# 已有环境：把 example-environment 替换为创建结果里的 ID，只打开并登录，不创建
.\.venv-webhook\Scripts\python.exe -B -m account_creation.webmail --environment-id example-environment
# 一次完整执行：实际创建一个新环境，然后打开本次返回的 ID 并登录
.\.venv-webhook\Scripts\python.exe -B -m account_creation.webmail --create-and-login
```

两种方式互斥，均可用 `--base-url` 指定 AdsPower API 地址，API 密钥沿用 `ADSPOWER_API_KEY`。邮箱账号读取 `PROFILE_CONFIG.remark`，密码读取 `email_password`；只登录已有环境不要求代理/分组等创建字段有效。创建后登录模式先检查邮箱资料，再调用原创建函数一次。创建成功立即显示环境 ID，若登录失败，使用已有环境模式重试登录，不要再次创建。

`webmail.login_webmail_in_environment(environment_id, config=None, ...)` 可供后续流程调用。它先获得 `shared.environment_lock` 公共锁，再通过 V1 `/api/v1/browser/start` 打开用户指定的可见浏览器，只调用一次，不重启或切换其他环境。启动时使用ip_tab=1保留AdsPower的IP信息页；通过 Playwright CDP 在同一环境另开邮箱操作标签页并显示在前台，不覆盖或关闭IP信息页。后续邀请、注册、图片和2FA流程继续在操作标签页执行。锁与既有消费者共用本仓库的本机锁目录；跨机器或不同锁目录不提供互斥保证。

页面地址固定为 `https://webmail.fatjie.com/`，按用户给出的 `#login-form`、`#rcmloginuser`、`#rcmloginpwd`、`#rcmloginsubmit` 填写并点击一次；隐藏 token 和时区字段由真实网页维护，不使用附件中的固定值。填写前核对页面和表单目标仍为指定 HTTPS 邮箱域名。

打开邀请/完整注册及断点续跑时，接通CDP后先通过`browser_permissions.allow_facebook_notifications`允许当前环境中`https://www.facebook.com`、`https://facebook.com`和`https://accountscenter.facebook.com`的notifications权限（granted），再开始页面操作。独立头像/背景图入口同样在Facebook导航之前应用。仅登录邮箱时不修改权限。使用[CDP Browser.setPermission](https://github.com/ChromeDevTools/devtools-protocol/blob/master/pdl/domains/Browser.pdl)，指定从当前环境页面读取的browserContextId，不使用会影响其他权限的批量grant/clear或全局覆盖，不修改网页Notification对象、AdsPower指纹或本机配置文件。缺少明确上下文ID、内核不支持或请求失败时停止、保留进度，完整CLI返回6并提示通知权限原因。

权限覆盖依赖控制会话存活，因此保留独立浏览器级CDP会话直至本次连接结束；每次手动重跑重新应用，不将其当作永久浏览器偏好。不依赖IP页存活，不关闭或覆盖已有页面；无页面时仅临时创建空白页读取上下文，再关闭本函数创建的空白页。测试使用真实离线Chromium核对页面加载时的Notification.requestPermission结果、原权限和上下文隔离；真实AdsPower内核仍由用户手动联调。

结果检查使用 Roundcube 的邮箱任务标识及 `#mailboxlist`/`#messagelist`，不能只凭 URL 变化认定成功。已有会话读取 `rcmail.env.username` 和 Elastic 侧栏账号区 `#layout-sidebar > .header > .username`；侧栏因窗口较窄而由 CSS 隐藏时仍能读取。标识去除首尾空白并忽略大小写，与当前配置邮箱一致才返回 already_logged_in，跳过填密码和点击登录；开启邀请选项时照常继续查找邀请，不清 Cookie 或退出登录。不从邮件正文、发件人、浏览器标签名猜账号。两个来源冲突、不同账号或未读到标识分别停止供手动核对。提交后如果页面提供账号标识且不匹配或冲突也停止。账号密码被拒绝、等待超时和控制连接失败使用固定脱敏原因，不重复提交、不打印网页内容或截图。成功或失败均保留浏览器及标签页；不带 --open-invitation 时仅完成登录。

退出码：0 为登录成功或已有匹配会话，1 为打开/登录或明确创建失败，2 为参数错误，3 为创建结果待核查。`--create-and-login` 连续运行会新建多个环境，因此登录重试应指定已有环境 ID。真实网站的成功/错误 DOM 标识目前依据用户表单与 Roundcube 标准结构，尚未在线确认。

参考：[AdsPower 打开浏览器 API](https://localapi-doc-en.adspower.com/docs/FFMFMf)、[Roundcube 任务状态](https://github.com/roundcube/roundcubemail/blob/master/program/include/rcmail.php)、[Roundcube Elastic 邮箱模板](https://github.com/roundcube/roundcubemail/blob/master/skins/elastic/templates/mail.html)。

## 完整流程断点续跑

对同一环境重复使用原命令：

```powershell
.\.venv-webhook\Scripts\python.exe -B -m account_creation.webmail --environment-id example-environment --submit-profile
```

`workflow.py` 在原公共环境锁内调度，`workflow_state.py` 将步骤状态原子保存到 Git 忽略的 `work/account_creation/workflows/`。文件名为环境ID摘要，文件仅含注册身份摘要、步骤状态及密钥/预期备注的SHA-256核查摘要；不新增明文凭据、验证码、URL、网页或截图。实际密钥仍只保存在用户授权的AdsPower备注中，恢复生成验证码前按指定环境回读，并与本任务摘要核对。

- 注册状态为prepared：继续邮箱及邀请，复用原生日。只在注册表单校验通过且已持久化submitting后点击Submit。
- 注册已尝试：跳过邮箱、邀请和注册表单，核对同环境的本人主页，成功后才能继续；无法确认就退出码6停止，绝不将状态退回prepared。旧记录可安全核查后迁入续跑；身份不符、文件损坏或后续进度与注册记录冲突时不重置。
- 已确认完成的头像/背景图直接跳过，不再次读取或分配文件。未完成图片仍用原分配和SQLite记录；saving只核查图像，不重新保存。必要导航可能重新执行以定位页面，不会重做图片或注册。
- 当前停在设置页：只有注册已确认本人主页、头像和背景图均有完成记录时，核对设置布局及头像菜单中的当前姓名后直接继续；只打开并关闭菜单，不点击 /me/ 回主页。账号不符或前序记录不足时停止，不凭设置地址跳过注册和图片。
- 2FA优先复用同环境唯一可确认的现有模态窗口。后续页面能核对时，补记前次操作完成并继续；多个候选窗口、账号不符或未知结构停止，不选择第一项或自行猜测。密码Continue、方法Continue、Next及Done的尝试在实际点击前持久化。
- 同一2FA弹窗可能保留前面步骤的隐藏面板。阶段、账号、输入框和错误提示只使用当前未被`aria-hidden=true`遮蔽且可见的节点；旧设置说明或验证码输入框不会干扰成功页核对。识别当前成功页后仍需核对本人、完整成功说明及原任务记录，才继续Done，不重发Next或重新绑定。
- 注册后进入Facebook及现有页面续跑时，若出现完整`Remember Password`卡片，先核对本人，再自动点击该卡片的`OK`并等提示消失；没有提示就继续。Done返回首页时也检查一次。仅处理Facebook页面提示，处理状态放在原续跑文件的可选记录中，兼容旧记录；已尝试且提示仍在时停止核查，不重复点击，也不操作浏览器的密码管理器。
- 通知设置若首个授权明确提示“上下文未找到”，会先核对当前连接唯一环境与默认上下文归属，再使用默认上下文对应的CDP参数方式继续；其他上下文或身份含糊时停止。通知失败始终使用已创建环境ID重跑，不用`--create-and-login`重复创建。
- 双重验证入口点击后若弹窗尚未渲染，`entry=attempting` 只允许等待结果，不再点击入口。唯一模态空壳或未就绪账号行可限时等待；识别账号选择页时先核对姓名与Facebook平台，再确认入口完成。进程重启后，可凭该待核查记录复用同环境唯一账号中心根页、`/password_and_security` 或 `/password_and_security/two_factor` 中尚未出现内容的页面等待；窗口丢失、多窗口、错误账号或超时均保留记录停止，不从设置页重发入口点击。
- Next结果不明：完整成功弹窗可以确认已启用并继续Done；仍在验证码页且没有明确拒绝提示时不再提交。仅明确出现已知验证码错误提示才允许下一次运行重新生成有效验证码。过期验证码及Python页面周期标记不跨进程复用，未发Next的旧输入可以在核对账号/密钥后替换。
- 备注写入不明：只回读并核对完整预期备注摘要，不重发POST；人工修改或密钥不符时停止。Done后中断可从账号中心、已返回的设置页或首页继续收尾；已完成任务再次运行仅核对首页和账号，不再执行业务。

恢复范围取决于当前可核查证据。浏览器丢失绑定弹窗、页面停在登录/验证页、操作是否成功仍不明确，或无法唯一定位页面时，会保留进度停止；此时请提供当前完整弹窗/页面，不删除检查点或用create-and-login再创建环境。真实页面仍由用户手动联调；当前没有生产消费者或跨机器续跑保证。

## 查找邀请并打开创建页面

在原命令后加 `--open-invitation`，登录后继续检查邮件并点击 Get started：

```powershell
# 已有环境：登录并打开唯一匹配的邀请，不创建新环境
.\.venv-webhook\Scripts\python.exe -B -m account_creation.webmail --environment-id example-environment --open-invitation
# 如果有多封候选，再加主题末尾的业务名称，精确匹配
.\.venv-webhook\Scripts\python.exe -B -m account_creation.webmail --environment-id example-environment --open-invitation --invitation-business "Example team"
# 明确创建一个新环境，接着登录并打开邀请
.\.venv-webhook\Scripts\python.exe -B -m account_creation.webmail --create-and-login --open-invitation
```

`mail_invitation.open_profile_invitation(page, target_business=None, ...)` 在当前已登录页面操作。它扫描 INBOX 的 Roundcube 分页（默认最多 20 页），只读取 `#messagelist` 的实际邮件行，不使用固定表头副本。按主题中的 `invited to create a user profile` 筛选，支持空白和大小写变化，不限制发件邮箱或显示名称。显示名称 Meta 不能单独认定目标邮件。主题中出现业务名称时，`--invitation-business` 与 `by` 后的名称精确匹配，不使用包含匹配。找不到或有多封候选均停止，不默认选最新一封，也不打开其他邮件来猜测。

唯一候选的 UID、行位置和地址从当前页面读取，扫描后返回对应分页重新定位并点击。正文在同页或 iframe 中均检查动态 UID 与所选邮件一致；正文需包含创建 user profile 的邀请内容，按钮文字 Get started 接受不换行空格。链接要求 HTTPS、真实 Facebook 主机、`/chinabusinesses/userprofile/` 路径及非空动态 token/id。多个相同链接的锚点去重，只点击一次；不同有效链接并存时停止核对。不会记录完整邀请 URL 或邮件正文。

点击后处理新标签页或当前页跳转，核对目标 URL、创建页面文字和可见密码输入框；过期、额外登录、其他页面或超时不报告创建页已就绪。成功后保留并显示创建页，不填写或提交注册资料。没有邀请结果或出现歧义时 CLI 返回 4，浏览器仍保留。邮件打开可能被邮箱标记为已读；不删除、移动或发送邮件。

入口打开也在同一个环境锁范围内执行。原邮箱登录 API 默认行为兼容，新增 `open_invitation` 和 `target_business` 可选参数；结果的 `invitation_status='opened'` 表示已确认创建页。真实邮件分页、正文 DOM 和创建页结构尚未在线联调，当前验证使用用户提供的表单/邮件结构及虚构页面。

参考：[Playwright 页面事件](https://playwright.dev/python/docs/pages)、[iframe](https://playwright.dev/python/docs/frames)、[Roundcube 分页实现](https://github.com/roundcube/roundcubemail/blob/master/program/js/app.js)。

## 填写资料并单次点击 Submit

按用户于 2026-10-15 确认的规则：完整英文姓名在顶部 `PROFILE_CONFIG.full_name` 填写，两个词按名在前、姓在后拆分；三词以上、中间名等情况停止，待明确规则。`name` 仍是 AdsPower 环境名称。注册密码直接复用 `email_password`，不新增 account_password；性别全部选 Custom，不根据姓名推断，也不随机性别。

```python
"full_name": "Example Surname",  # 用你提供的完整姓名替换；英文名在前、姓在后
```

生日按执行当天（UTC+8）随机生成，年龄为已满25、未满50周岁，处理闰年/生日边界。单一原生 date 输入采用 ISO 值；文本控件根据明确的 yyyy/mm/dd、dd/mm/yyyy、mm/dd/yyyy 等占位符及分隔符识别。文本日期失焦后若被页面规范成英文月份（例如Feb 3, 1990、February 3, 1990、3 Feb 1990）或明确ISO日期，按确定格式回读；英文月份使用固定映射，不依赖Python主机locale。仍逐一比较年月日与原生成值，不猜测另一种数字年月日顺序，不接受无效或不一致日期。分开的年月日输入/下拉控件按标签或 bday-* autocomplete 定位，月份选项优先按文字语义匹配，不假定选项值从1开始。无法判断顺序、控件只读或回读不一致时停止，不猜测。

```powershell
# 已有环境：登录、打开邀请、单次 Submit，进入本人主页并顺序完成头像和背景图保存核查
.\.venv-webhook\Scripts\python.exe -B -m account_creation.webmail --environment-id example-environment --submit-profile
# 也可明确创建新环境后完成上述流程；每次执行该命令都会创建新环境
.\.venv-webhook\Scripts\python.exe -B -m account_creation.webmail --create-and-login --submit-profile
```

`--submit-profile` 包含打开邀请步骤，可用 `--invitation-business` 精确筛选主题业务名。完整姓名/邮箱密码、可用头像及背景图在创建环境前先校验；实际分配时再次检查。提交后自动执行下面的主页导航、头像、背景图、设置、双重验证入口、选择当前 Facebook 账号、密码复核、选择验证器方式、读取设置密钥及追加到当前环境备注步骤，不必增加参数。备注核对后点击 Enter code 并填写六位验证码，核对后单次点击 Next，等待当前账号完成弹窗并单次点击 Done，再点击 Back to Facebook Settings 和 Home，确认返回首页后停止。没有此参数时，原命令不会提交注册。开发对话仅改代码和离线验证，实际流程继续由用户手动运行。

执行器在同一个公共环境锁内，先从 `RegistrationState` 取得本环境的固定生日，再开浏览器。检查点保存在 Git 忽略的 `work/account_creation/registration/`，文件名为环境 ID 摘要，内容仅含生日、身份摘要及状态，不保存明文姓名、邮箱、密码或邀请 URL。提交前失败时重试沿用同一个生日；身份配置变化或状态文件损坏时停止核对。

表单按标签定位，不写死 js_* ID；邮箱自动带入，只核对而不修改。填写姓名、共享密码、Custom 和生日后，回读全部字段，检查原生必填/aria-invalid 和 Submit 是否启用。Custom 若引出尚未满足的必填项，先停止；没有获取相关字段结构时不擅自填写。

点击前原子保存 submitting 检查点，点击后保存 submitted_needs_review；无论控制连接中断、超时、重启或再次执行，已有非 prepared 状态都阻止再次 Submit。同一页面内也有重复提交保护。注册步骤提交前失败退出码5，已有/含糊提交状态或后续主页未确认时退出码6。保留浏览器和页面，不能删除检查点来绕过重复保护。

## 提交后进入本人主页

`profile_home.open_own_profile(page, full_name, ...)` 等待具有 `role=button`、`aria-label="Your profile"` 的头像控件。只在 aria-expanded=false 时点击一次；已展开则直接读取菜单。只接受唯一可见的 `/me/` 本人入口（也支持 Facebook 的绝对地址形式），其姓名必须与 full_name 一致，规范空白和大小写后比较。不会固定姓名、动态 CSS 类或头像图片地址，也不会点击其他资料入口。

点击姓名后等待相同姓名的可见标题；兼容新版姓名由普通 span 包在按钮中的结构：必须在唯一可见 main 内，从唯一 Profile picture actions 向上最多六层，在未扩展到 main/整页之前找到同一局部页头内的准确姓名按钮和唯一可用 Edit profile 链接。不会用帖子或侧栏中的姓名文本代替。核对仍在 Facebook 且已离开注册、登录或验证路径后，才返回 `profile_status='opened'` 并保存 `profile_home_opened` 检查点。续跑使用相同核对规则，当前页已符合时不重开头像菜单；此状态同样禁止再次提交注册。随后执行头像上传；进入主页不表示资料完善和 2FA 已完成。

头像未出现、菜单状态不明、姓名不符、多个入口或主页未能确认时，停止供人工核查；已保存的提交记录保持不变，不重试 Submit。新版识别依据用户提供的完整 HTML，已用虚构离线页面验证，真实运行仍由用户联调；未知结构会停下保留页面，不单凭 URL 变化报告成功。现有提交记录不会因导航调整而被重置。

头像裁剪预览的 `Move crop area` 内包含图片视口和拖动提示两个直接 div。保存前只选择含图片的唯一直接 div，检查图片加载与正方形尺寸；截图核对期间临时隐藏无图片的提示兄弟层，截图后还原。若上次在 Save 前停止且原预览仍在，完整入口根据已完成主页与 `preview_ready` 记录核对当前账号，再将预览与原分配图片内容核对，通过后继续单次 Save，不重复上传或消耗新图片；第三次上传的现有预览也可保存。遮罩将背景标为 aria-hidden 时，仅在这些预览恢复条件成立时核对背景身份。预览不符或结构含糊会停止；`saving`/`saved` 仍只核查，不重复保存。

## 按数字文件名上传本地头像

默认读取 `C:\Users\Admin\Desktop\picture\Custom`，不随机、不联网找图或生成图。文件按正整数命名，支持 PNG、JPG/JPEG、WebP、BMP，例如 `1.png`、`2.png`、`10.png`；按数字顺序使用，2 在 10 前面。编号可以不连续，但不能同时放入 `1.png`、`01.jpg` 等相同数字编号。非数字文件名及其他后缀不参与分配，不扫描子目录。水印由用户提前确认，程序不检测或擦除水印。

`avatar_files.AvatarStore` 在 Git 忽略的 `work/account_creation/avatars.sqlite3` 记录目录摘要、环境摘要、数字文件名、文件摘要、尝试次数、视觉核对特征及状态，不保存姓名、邮箱、密码、截图或图片内容/URL。SQLite 事务保证多个进程不会把同一编号分给不同环境。分配即占用，不等待最终保存；注册/上传失败也不释放或转给其他环境。同一环境重试仍用原图，不重新取下一张。旧版分配库在事务内升级到 version 2，保留原有分配，新增尝试次数和核对特征列；不要删除库来升级或重置次数。

重试时原图缺失、内容改变或目录改变会停止，不能自动换图。已使用记录不随源图片删除而消失；需要补充图片时追加更大编号，不回头使用后来加入的小编号。图片耗尽时停止，不循环复用；顺序中的下一张损坏时也停止，不默默跳过。不要删除或重置分配库，否则历史使用信息会丢失；跨机器应共同保留同一份分配记录，当前不提供跨机器共享分配服务。

图片在打开浏览器前实际解码校验，支持单帧、最大20 MB且不超过2500万像素；扩展名须与内容一致。上传前再次核对文件摘要，并将核对过的同一份字节交给 Playwright，原图片不改写。

`avatar_upload.upload_profile_picture` 是底层预览步骤：按 `Profile picture actions` 定位头像，菜单已展开时不重复点击；在指定头像菜单内点击 `Choose profile picture`，只使用 `Upload photo` 同一父节点中的唯一图片文件输入框。通过 `set_input_files` 选择已分配图片，无需操作系统文件选择窗口。文件选择前保存 uploading 并累加尝试次数；等待图片有效加载、Save 启用、无错误/进度提示并离开选图入口后保存 preview_ready。该底层函数只确认预览；完整流程和独立手动入口现均调用 `upload_and_save_profile_picture` 继续保存和核查，无需新参数。

`avatar_save.py` 将操作限定在用户提供的 `dialog[aria-label="Choose profile picture"]` 内，通过 `Move crop area` 裁剪区域检查图片完整加载，等待唯一的 Save 启用，读取裁剪视口的内存截图并保存核对特征，然后先保存 saving 检查点，再点击一次 Save。保存完成后，核对个人主页 `Profile picture actions` 内头像图像，再刷新同一主页重新核对；通过后保存 saved，返回 `avatar_status='saved'`。SVG 头像也用元素截图核对，不额外直连下载 CDN 图片，不凭弹窗关闭或图片 URL 变化报告成功。

核对使用 Pillow 的中心区域、双方向差异哈希及颜色均值/标准差，容忍缩放、圆形边缘及轻微压缩差异；不使用 AI、不作人物身份识别，不要求图片文件哈希相同。图片和元素截图只在内存中处理，SQLite 保存的是哈希/统计特征。该相似度规则是工程核查，阈值及真实页面结构尚待用户手动联调，不能视为图像一致性的数学证明；无法确认时保留保存中状态，供人工核查。

常规缩略图核对通过就继续，不额外打开头像菜单。仅当刷新后的缩略图仍无法确认时，`avatar_photo.py` 才点击 Profile picture actions（已展开不重复点击），在指定头像菜单内点击唯一的 See profile picture。照片链接须为 Facebook HTTPS 的 photo 路径及唯一有效的动态 fbid；不固定照片 ID、CDN 地址或签名参数，也不直接导航猜测的图片链接。

备用核查等待对应 fbid 的照片页，只从唯一可见的照片 dialog 或 main 区域选择已完整加载、尺寸足够的大图；若有多个相近大小且来源不同的图片则停止，不猜测。大图可能保留原始长宽比，因此尝试有限位置的方形裁剪，与本次裁剪预览的特征比较；候选裁剪至少覆盖短边的70%，沿用同一匹配阈值，不靠小局部拼凑匹配。打开照片页或大图加载成功均不足以确认保存；内容匹配后返回原个人主页，再标记 saved。照片错误、重定向至其他 fbid、内容不符或结构不明时保留当前页面和 saving 状态，不重复上传、Save 或分配下一张。该查看器结构仍需真实页面联调，尚未在线验证。

首次上传加两次重传，最多3次文件选择，次数跨进程保存。保存前预览加载失败/超时，可点击同一窗口内的 Cancel 并确认窗口关闭，再传原图。点击 Save 后，仅在窗口内出现明确上传/保存失败提示且无进行中标识时才 Cancel 并重传；不能把等待超时直接当失败。缺少 Cancel、窗口无法关闭、到达重传上限、控件结构不明时停止，不取下一张图片。该次数限制不改变环境与文件的对应记录。

保存请求含糊时状态保留 saving；再次运行头像独立入口只检查头像及刷新，不重新上传或再次点 Save。saved 状态同样仅核查，核查成功可再次返回 saved。视觉特征缺失/损坏时停止。注册提交检查点仍独立保护，不因头像失败重新 Submit。退出码6表示结果需要核查，7为文件/分配/上传前错误或重传用完；浏览器和页面保留。

已有注册检查点时，现在可以用同一环境的完整 `--submit-profile` 续跑（见下文）。也保留独立入口，核对本人主页并完成头像上传/保存，或仅核查历史保存结果：

```powershell
.\.venv-webhook\Scripts\python.exe -B -m account_creation.avatar_upload --environment-id example-environment
```

该入口从 PROFILE_CONFIG.full_name 核对姓名，不需要邮箱密码；只打开已有环境并新建 Facebook 标签页，不登录邮箱、不读邀请、不创建环境或再次 Submit。使用相同公共环境锁，同环境沿用原分配；原有其他标签页不关闭。完整流程和独立入口均支持 `--avatar-directory` 指定头像目录；完整流程仅在与 `--submit-profile` 一起使用时接受该参数。

依赖 Pillow==12.3.0 已加入 requirements-webhook.txt。参考：[Playwright 文件上传](https://playwright.dev/python/docs/input#upload-files)、[Pillow 图片校验](https://pillow.readthedocs.io/en/stable/reference/Image.html#PIL.Image.Image.verify)。

## 按顺序上传背景图并 Save changes

头像确认返回 saved 后，完整 --submit-profile 流程才继续背景图。默认读取 `C:\Users\Admin\Desktop\picture\background`，与头像相同按正整数编号排序（1.png、2.png、10.png）；同样支持 PNG/JPG/JPEG/WebP/BMP、实际解码、文件摘要检查及大小限制。可以用 `--background-directory` 指定其他目录，该参数在完整入口中须与 --submit-profile 一起使用。PROFILE_CONFIG 无需新增字段。

`cover_files.CoverStore` 复用本模块的文件校验/SQLite 分配工具，但使用独立的 `work/account_creation/covers.sqlite3`，背景图分配与头像互不消耗。记录只含环境/目录摘要、文件名、文件摘要、核对特征、尝试次数与状态，不存照片、截图、账号密码或图片URL。不同环境顺序分配下一张，同环境重试沿用原图；已分配原图改变或图片耗尽则停止，不循环、不自动换图。完整流程打开浏览器前预分配两类图片，前面步骤失败也不释放分配。

`cover_upload.upload_and_save_cover` 按语义点击 Add cover photo，已展开不重复点击，再点击唯一可见菜单中的 Upload photo。通过 Playwright 文件选择事件直接传入已验证的文件字节，不操作 Windows 文件窗口。上传前记录已有图片来源；上传后等待唯一可见启用的 Save changes。优先核对唯一 main 内 `img[data-imgperflogname="profileCoverPhoto"]`，不将同图的装饰层、不同地址参数或帖子图片当成另一封面；明确标记存在但未加载时不回退装饰图，多个明确封面节点仍停止。没有该标记的旧版页面保持保守的尺寸/位置筛选，并在比较候选前排除旧来源。

核对截图按图片与祖先裁剪容器、当前视口的交集截取实际可见横幅，不截图被裁掉的原始图片范围；截图时临时隐藏封面拖动区域的相邻提示文字层，完成后恢复。保存前还按横幅比例，对原分配图片的有限裁剪位置做图像特征核对，阈值保持原样。未确认预览、图片不符、不明确候选或错误提示时不保存；代码不调整背景图位置，沿用当前网页位置。

背景图视觉特征按横幅比例归一化后提取，独立于头像的圆形视口。保存前依次记录 preview_ready、预览特征及 saving，然后点击一次 Save changes。等待保存编辑条消失，检查背景图内容，再刷新原主页核对；通过后保存 saved、返回 cover_status='saved'。保存结果不明或已保存状态重跑时仅核查，不重复文件选择或保存。自动图片核查仍为工程相似度规则，不能保证所有视觉场景。

本次给出的 Cancel 为 aria-hidden=true 且 aria-disabled=true，代码不会强点或使用该隐藏取消按钮，也不因保存结果含糊而 Cancel/重传背景图。上传前失败修正后可单独重试，仍用原图；文件选择次数由已有工具限制为最多3次，保存中结果未确认则仅核查。背景图错误退出码8，结果需要核查退出码6。头像或注册失败不会进入背景保存，背景失败也不重做头像或注册。

完整入口重跑时，`uploading` 或 `preview_ready` 记录若保留原预览及唯一 Save changes，先核对当前账号与原分配图片，再从该预览继续一次保存，不再次选择文件或消耗上传次数。原预览丢失但还未写入 `saving` 时，只有唯一可用 Add cover photo、没有保存按钮/封面节点/编辑或加载标记，也没有可确认的现有横幅，才刷新同一主页并再次核对空白状态至少稳定200毫秒；通过后重选原分配的同一文件，继续原来的上传次数预算，不换图或重置记录。每次手动运行最多执行本次重选，不自动循环。刷新后出现封面、图片不符、页面状态不明或出现没有对应上传记录的预览时停止。`saving`/`saved` 即使页面空白也只核查，含糊保存请求不重发。

已有环境只处理背景图：

```powershell
.\.venv-webhook\Scripts\python.exe -B -m account_creation.cover_upload --environment-id example-environment
# 如需另选目录，加 --background-directory；默认就是桌面的 picture/background
```

独立入口只读取 full_name 核对本人主页，通过同一公共环境锁打开指定环境、新建 Facebook 标签页；不创建环境、登录邮箱、读取邀请、再次 Submit 或上传头像。保留浏览器供查看。

用户已提供完整封面编辑页 HTML，包含封面语义标记、同图双层和拖动提示。已用虚构离线页面验证定位、可见裁剪、提示层与预览续跑；保存后真实结构和图片核对仍需用户手动联调，不会仅凭 Save changes 点击或消失就报告成功。

## 背景图核查后进入 Settings

完整 `--submit-profile` 在背景图返回 saved 后，调用 `settings_navigation.open_settings_page`，依次点击 Your profile → Settings & privacy → Settings。头像菜单已展开时不重复点击头像；按可见角色、准确名称和 Facebook HTTPS `/settings` 入口核对，不依赖动态类名、头像地址或固定账号。独立头像/背景图入口仍只完成各自图片步骤。

点击设置后需同时确认 `/settings` 地址及唯一可见 main。旧版以 main 内 Settings 或 Settings & privacy 标题核对；用户提供的新版标题在侧栏，因此改为共同核对：main 的可访问名称 Settings、其中 Find the setting you need 标题及 Settings search input box、Navigation within settings 侧栏中的一级 Settings & privacy 标题，以及该侧栏内指向准确 HTTPS 账号中心根路径的唯一 Accounts Center 链接。标识允许限时加载；不把页外标题或 URL 单独作为成功证据。通过后返回可选 `settings_status='opened'`；已在确认过的设置页则直接返回。完整流程随后继续下面的双重验证入口导航。

重跑时若停在当前设置页，恢复器要求注册记录为 profile_home_opened 且有头像/背景完成步骤，再经 Your profile 菜单核对唯一 /me/ 入口姓名，随后关闭菜单，保持设置页继续。不点击 /me/、不重开本人主页、不重做注册或图片；账号不符、布局或记录不足则停止。新版依据用户完整HTML用虚构离线页面验证，真实运行仍由用户联调。缺少确认标识、入口歧义或跳到登录/验证页时退出码6提示设置导航需要核查。

导航失败保留此前注册和图片检查点，不重新 Submit、分配图片或点击保存。可使用完整命令恢复导航，不得删除检查点；已有环境也可由用户直接在保留页面手动进入设置。此步骤不新增 PROFILE_CONFIG 字段，不改共享接口或生产启动方式。

## 双重验证入口及选择当前 Facebook 账号

设置页确认后，`security_navigation.click_two_factor_entry` 点击 Accounts Center，核对 `https://accountscenter.facebook.com/`。入口的可访问名称包括下方说明文字，所以按 Accounts Center 前缀与准确目标域名/路径共同识别；不依赖动态类名。兼容当前页跳转、新标签页及稍晚打开的弹窗，切到对应窗口继续并保留原页；多个弹窗或跳往其他域名时停止。

账号中心内点击唯一可见的 Password and security 链接，先核对 `/password_and_security/` 目标，再等待同路径页面和唯一启用的 Two-factor authentication 按钮。只点击该按钮一次并返回所在页面，保留可选 `two_factor_status='clicked'`。完整流程随后继续用户提供的账号选择弹窗；该底层入口函数仍只到点击入口，保持原行为。

`security_navigation.select_two_factor_account(page, full_name)` 等待唯一可见的模态 `Two factor` 弹窗，核对内部 Two-factor authentication 标题及 Choose an account to set up two-factor authentication. 说明。在此窗口内寻找同时包含可见配置姓名和准确 Facebook 标识的唯一启用账号按钮，点击整行一次，返回可选 `two_factor_account_status='clicked'`。姓名来自已有注册资料/PROFILE_CONFIG.full_name，规范大小写和空白，不固定姓名、头像地址、动态 ID 或 CSS 类，也不按行序号选择。其他姓名、同名 Instagram、隐藏内容、多个匹配或非账号选择弹窗不能代替核对。

账号选择也在点击前单独标记当前进程页面，超时不自动重选；失败退出码6说明双重验证账号选择需要核查，不打印姓名或底层错误。即使点击成功也只表示账号行已点击，不保证后续页面完成或2FA已开启。完整流程接下面用户已授权的密码复核，底层账号选择函数仍只点击账号行。

入口点击前标记本次页面，点击超时也不自动重试；结果不明时退出码6提示双重验证入口需要核查，保留窗口及此前业务检查点。此标记仅用于当前进程页面，跨进程仍不得绕过注册检查点重新跑完整提交。当前没有新增独立2FA CLI或配置字段；不会调用其他业务的 TOTP，也未接入生产消费者。真实账号中心和后续页面仍由用户手动联调。

完整Workflow保留上述页面防重标记，另外用持久化entry尝试记录保护跨进程。入口调用返回后等待已知弹窗阶段，不能将尚未渲染的普通账号中心页面当作“需要再点击入口”。确认当前账号选择窗口后继续选账号；没有证据时只等待并停止，不清除标记或自动补发点击。

## 原注册密码复核及单次 Continue

账号选择后先识别当前阶段。有些会话直接出现Authentication app方式页，不要求重新输入密码：必须已有本任务准确账号选择证据，并核对唯一TOTP方式控件/Continue及没有活动密码输入，才将password记为`skipped`，返回`password_confirmation_status='not_required'`并继续。若原密码Continue已尝试且当前方式页已出现，则核查为已完成，不重复提交。旧进度文件兼容读取，只有password允许这种跳过，不把未知页面或缺少账号选择证据当成无需验证。

确认账号行已点击后，完整流程在同一账号中心页面调用 `security_navigation.confirm_two_factor_password(page, password)`，密码直接使用已有注册数据中的 password，即 PROFILE_CONFIG.email_password；不新增 account_password。按 Password 标签定位，而不是动态输入 ID；必须属于唯一可见的模态 dialog，且为唯一可编辑的 type=password。先确认同窗口 Continue 唯一，以及存在的原生表单目标仍为账号中心，再填写密码，回读确认一致、输入有效，等待 Continue 启用后只点击一次。

点击前独立标记当前进程页面，超时也不自动重复 Continue。返回可选 `password_confirmation_status='clicked'`，底层密码函数到此返回；完整流程继续下面已授权的验证器方式选择。该状态不声称密码复核通过或2FA已启用。输入错误/窗口缺失/多个控件、域名或表单目标不符时退出码6提示密码复核需要核查，不重做账号选择、图片保存或注册。密码及网页内容不打印、不新增持久化或截图，错误使用固定脱敏文字。

用户目前只提供密码框和 Continue 局部节点，完整密码确认容器尚未提供；当前按账号中心唯一可见模态窗口保守定位。若实际为其他结构则停止供用户核查，不退回全页点击同名按钮。实际运行由用户手动验证；复核结果没有独立成功标志，后续步骤需实际出现方法控件才继续。

## Authentication app/TOTP 及单次 Continue

完整流程在密码 Continue 返回 clicked 后，调用 `security_navigation.select_authentication_app_method`。定位账号中心唯一可见模态窗口内的 Authentication app 单选项；可访问名称允许包含用户给出的说明和 Recommended 文字，但须核对原生 type=radio、name=twoFactorMethod、value=TOTP。不依赖动态 aria-labelledby ID 或 CSS 类。

若原生单选项已选中，就不重复点击；未选中才使用 check 选择。确认原生选中状态、存在时的 aria-checked=true，以及该窗口同组只有一个可见选中项，才单次点击同窗口唯一且启用的 Continue。窗口仍含 Password 框、方法/按钮重复、状态冲突、禁用或域名不符时退出码6提示验证器方式选择需要核查。提交前独立标记当前进程页面，点击超时不自动重试；失败不重新提交密码、选账号、取图或注册。

返回可选 `authentication_method_status='clicked'`，底层方法选择函数到此返回，完整流程继续下面已授权的密钥读取。该状态只表示 TOTP 已确认并点击本阶段 Continue，尚未完成绑定或开启2FA。用户目前仅提供方法 label 和 Continue 局部节点，完整方法窗口尚未提供；当前按唯一模态窗口保守匹配，真实页面仍待用户手动联调。不新增配置、独立CLI或公共 TOTP 接口。

## 只读获取设置密钥，暂存在内存

`totp_setup.read_totp_setup_key(page, full_name)` 在账号中心核对唯一可见模态窗口内的 Instructions for setup 标题、配置姓名与 Facebook 标识，并确认 Copy key 和 Enter code 入口唯一。沿 Copy key 的少量祖先限定寻找前一文本行的可见叶子 span；不扫描整页搜密钥，不点击复制、不操作剪贴板或二维码。缺失、多个候选、身份不符或结构不明确时退出码6提示设置密钥读取需要核查，保留页面，不重新执行之前步骤。

读取后去空白并统一大写，接受16至128个 Base32 字符，实际解码并回编码核对有效性，不固定截图中的值或32字符长度。返回 `TotpSetupKey` 对象，默认 str/repr 隐藏内容、不提供普通 JSON/Pickle 导出，后续程序需显式 reveal 获取规范值。完整结果新增可选 `totp_key_status='read'` 和默认展示隐藏的 `totp_setup_key`；不新增账号配置或公共接口，不导入现有业务 TOTP。

密钥由当前 Python 进程的返回结果持有，CLI 不打印内容。底层读取函数保持只读，完整流程按用户最新授权继续追加到下面说明的 AdsPower 当前环境备注，不写入 PROFILE_CONFIG、本机检查点、数据库、日志、截图或剪贴板。已有注册记录禁止再次点击 Submit，完整命令改为恢复后续进度；当前不新增独立密钥读取CLI。完整流程备注核对后继续下面的验证码填写与单次Next；绑定及启用结果仍待后续核查。

实际完整设置弹窗 DOM 仅有截图及密钥区局部节点，当前按所见标题、账号文字和相邻结构保守实现；真实结构仍待用户手动联调，结构不同会停止。测试只用标准库生成的虚构密钥和完全拦截的离线页面，不复用用户截图中的真实密钥。

## 将密钥追加到刚创建环境的备注

`profile_remark.save_totp_key_to_remark(environment_id, key, ...)` 接在完整流程读取密钥之后，使用创建时返回/用户明确指定的同一 environment_id，通过 AdsPower 查询当前备注并保留原文。非空原备注末尾没有 `|` 就补上，再追加规范密钥及结尾 `|`，形成例如 `邮箱|密码|密钥|`；空备注直接写 `密钥|`。末尾已有完全相同的规范密钥时不重复追加，缺少结尾只补 `|`；不同旧密钥或其他字段保留，不重写前缀。

调用仍在完整流程公共环境锁内。写入前重读比较，发现备注已变化就停止；写入请求只发送 user_id 和 remark，不更新名称、代理、指纹或其他平台字段。写入后再查询该 ID，完整备注与预期一致才返回可选 `remark_status='verified'`。写入超时/异常响应可能已送达时只回读确认，不自动重发 POST；不能确认或明确拒绝则退出码6，保留当前页面和此前检查点。AdsPower 接口不提供此处使用的原子比较写入，手动修改备注仍应避免与该步骤同时进行。

按用户明确要求，密钥会持久化到 AdsPower 环境备注，覆盖此前仅内存阶段约定；CLI 只报告保存核对状态，不打印备注或密钥，也不新增本机明文文件。备注核对成功后继续下面已授权的验证码填写。没有新增账号配置、独立备注CLI、共享接口或生产消费者；开发仅离线验证，真实更新仍由用户手动运行。

## Enter code、六位验证码、Next 与 Done

只有 `remark_status='verified'` 后，完整流程才调用 `totp_code.fill_totp_setup_code(page, full_name, key)`。再次只读核对设置弹窗账号和密钥与已保存对象一致，然后单次点击 Enter code。在唯一可见模态窗口核对标题 Get your code from your authentication app、姓名/Facebook 标识及六位码说明，按 Enter code 标签找唯一可编辑、type=text、maxlength=6 的空输入框，并核对同窗口 Next 唯一存在。动态 ID/CSS 不参与定位；页外相同按钮不会操作。

本模块用 Python 标准库实现 [RFC 6238](https://www.rfc-editor.org/rfc/rfc6238) 的 SHA-1、30秒、六位 TOTP，不导入邀请业务或新增共享接口/依赖。使用系统 Unix 时间，与显示时区无关；剩余有效期不足8秒时，在限时内等待下一轮。页面检查后重新取时间并填入一次，保留前导零，回读值及输入有效性、核对仍在正确账号验证码页且未跨过有效期，返回可选 `totp_code_status='filled'`。此状态仅表示填写确认，底层填写函数不点击 Next；完整流程继续下段单次 Next，不代表绑定或2FA启用。

点击/填写前页面标记防止当前进程重复操作；点击送达后超时、输入被改写、账号/页面不符、过期或自动跳页均退出码6，保留页面及先前检查点，不自动重填或重跑注册。验证码不返回、打印或保存，CLI仅报告步骤状态，不打印验证码；人工停留后验证码可能过期。没有新增独立填码CLI，已有注册检查点仍禁止为到达后续阶段而重复Submit。真实页面和系统时间同步由用户手动联调。

完整流程在 filled 后调用 `totp_code.click_totp_code_next(page, full_name, key)`。本页填写成功时只记录原验证码周期整数；点击函数要求该标记存在，再核对正确账号/验证码页、原周期生成码与输入值完全一致、输入有效及唯一可见 Next 已启用。等待按钮后重查系统时间，须仍在原周期且至少剩余3秒，否则停止人工核查，不自动重填。单次点击前标记防重发，点击超时上限取当前余量减一秒与常规上限的较小值；含糊结果不重试。失败退出码6；成功返回新增末尾可选 `totp_next_status='clicked'`，底层Next函数至此返回；完整流程继续下面已授权的Done，不宣称最终启用结果。没有独立 Next CLI、配置、凭据存储或共享接口变更；实际执行继续由用户手动运行。

只有 `totp_next_status='clicked'` 且本页具有Next成功点击标记时，完整流程才调用 `totp_done.click_totp_setup_done(page, full_name)`。用户已提供完整弹窗，按唯一可见模态窗口的标题 **Two-factor authentication is on**、当前姓名/Facebook以及验证器说明定位并核对；仍有验证码/密码/无效输入或Next/Copy key控件时停止。仅点击同窗口唯一可见且已启用的Done一次，点击前独立标记，送达后超时也不重复；成功返回新增末尾可选 `totp_done_status='clicked'`，底层Done函数至此返回并设置本页成功标记；完整流程继续下面返回首页。CLI仅报告步骤状态，失败退出码6。不新增配置、独立CLI、凭据持久化或公共接口。真实弹窗父级、页面变化及最终启用核查仍由用户手动联调。

浏览器控制兼容说明：公共 `bounded_browser_call` 在内部调用完成后将Page/Handle等结果转换为Playwright同步API对象，保留原超时行为。此前new_page返回内部Page导致后续bring_to_front缺少_sync的问题已修复，离线回归使用实际同步Page而非全mock。创建成功后中断，保持配置不变，用 `--environment-id 已创建ID --submit-profile` 继续；prepared状态继续邮箱和注册，其他状态先核查注册结果再恢复后续步骤。不重复使用create-and-login，不删除检查点。

## Done 后返回 Facebook 首页

完整流程在Done确认点击后调用 `return_home.return_to_facebook_home(page, settings_page=...)`，原设置页引用在进入账号中心前保留。本页Done成功标记必须存在；在账号中心核对唯一可见且启用的 **Back to Facebook Settings**，等待Done入口消失后单次点击。返回Facebook `/settings`地址后，复用已有设置页main/标题检查。若账号中心由页面自身关闭独立窗口，只接回调用方保留的原设置页；不扫描、猜测或主动关闭标签页。

在设置页按 **Home** 链接准确名称定位，核对HTTPS Facebook根路径目标及同页打开方式，点击一次，再以根路径、唯一可见main、Your profile按钮及Home链接确认到达首页。返回实际首页Page，结果末尾新增可选 `facebook_home_status='opened'`，随后停止；不会发帖或继续其他页面动作，也不据此判定2FA最终启用结果。两次点击各自提前标记；超时/结果含糊、域名/路径/控件不符时退出码6保留页面和此前检查点，不重试或重复注册。没有新增配置、依赖、独立CLI、凭据存储或共享接口，浏览器保持打开；真实设置/首页结构仍由用户手动联调。

接口依据：[AdsPower 按 ID 查询环境](https://localapi-doc-en.adspower.com/docs/u8m2Ie)、[更新环境备注](https://localapi-doc-en.adspower.com/docs/GMvym2)。

离线页面覆盖了用户提供的动态标签/aria-labelledby、Custom 单选、div[role=button] Submit 及不同日期格式。参考：[Playwright 输入与日期控件](https://playwright.dev/python/docs/input)。

异常约定：

- `ProfileValidationError`：尚未发送请求，修正参数后可以调用。
- `ProfileCreationError`：API 明确返回失败代码，错误文本不含原始响应或凭据。
- `ProfileCreationUncertain`：超时、HTTP 异常、无效响应或成功但缺少 ID，须先核查是否已经创建，不能自动重试。当前未实现自动核查及持久化恢复，调用方须保留此状态。

程序不将凭据写入日志或额外文件；临时配置按用户要求直接在本机源码填写，真实填写内容不能提交。`to_payload()` 的原始字典可能含备注和代理密码，调用方不能直接打印。没有自动重试、重定向跟随或 V1/V2 自动降级，避免重复创建。

离线测试：

```powershell
.\.venv-webhook\Scripts\python.exe -B -m unittest discover -s tests -p "test_account_creation*.py"
```

待确认实际代理/部署规则、真实注册控件、个人主页标题及头像保存前后结构，再接后续资料完善及 2FA；上游共享表格读取仍待字段协议。
