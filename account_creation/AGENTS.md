# 账号创建模块

开始工作先读根目录 AGENTS.md、docs/architecture.md 和 docs/status/account_creation.md。

本模块负责 AdsPower 新建环境及后续邮箱邀请注册、资料完善和 2FA 创建。当前实现环境创建接口、独立代理检测、邮箱登录、邀请入口打开及注册资料填写/单次提交，不接入现有邀请消费者或生产启动器。

用户已明确当前实际创建由用户手动运行，代理开发对话不代为执行创建。网络检测与创建必须分开，检测成功不能触发创建；只开发和离线验证，不以真实代理或创建环境验证代码。后续代执行需要用户明确改变此安排。保持 profiles.py 顶部用户填写的本机临时配置，不把资料打印到工具输出。

用户要求自动化启动时显示AdsPower IP信息页；start_environment固定ip_tab=1，headless=0。后续另建邮箱操作页，不覆盖/关闭IP页，不因显示启动页重启环境或重复创建。实际浏览器打开和邮箱登录同样由用户手动运行，开发不能用真实账号验证。webmail 的已有环境入口不得创建新环境；只有用户明确手动使用 --create-and-login 时才串联创建和登录。打开前持有公共环境锁，保留页面供核查，不关闭或重启环境，不自动重复登录。

已有邮箱会话从rcmail.env.username及Elastic侧栏页眉的.username核对当前配置邮箱；窄窗口CSS隐藏页眉仍可读取，不从邮件内容或标签标题猜账号。账号一致跳过表单登录并按参数继续邀请，不清Cookie或退出；来源冲突、不一致或无标识时停止。保持公开接口和结果already_logged_in兼容，开发仅用拦截的虚构网页验证。

用户最新要求进入Facebook前自动允许通知（覆盖此前拒绝）：webmail的邀请/完整及续跑入口、独立头像和背景入口，接通CDP后先调用browser_permissions，仅针对当前环境明确browserContextId及Facebook/www/账号中心三个HTTPS origin设置notifications=granted。只登录邮箱不设置，不批量grant/clear，不修改其他权限、指纹或网页Notification。保留浏览器级权限会话至本次连接结束，每次重跑重设；探测会话及时释放，不关闭用户页面。身份缺失或无法核查的协议失败停止供核查，不盲目回退默认/全局上下文或默默继续；首个授权明确上下文不存在时的严格默认归属核查兼容见下段。开发仅离线测试。

用户实测首个www通知授权返回浏览器上下文未找到，兼容路径仅在这个明确拒绝时启动：当前连接只含所选一个Playwright上下文、Target.getBrowserContexts无额外创建上下文、Target.getTargets内原锚点仍唯一且全部page属于同一目标上下文，且defaultBrowserContextId准确相同，才能省略Browser.setPermission的上下文参数，仍逐个指定三个origin及notifications。老内核缺默认ID字段时，只能创建本次独占默认about:blank页并回读其上下文与选定环境一致，才完成同等证明；仅关闭本次返回的新目标，若返回已有目标ID则不关任何原页且停止。其他上下文/混合页面/默认ID不符、身份缺失、后续origin失败、超时或未知错误都不走该兼容。首个明确失败后最多一次经核实的默认授权；失败即停，不批量grant/reset或重启环境。该路径覆盖早期禁止任何默认参数省略的规则，仍禁止未核实回退或改变其他环境。

通知权限底层失败必须报告固定阶段与脱敏原因分类，区分临时页创建、页面CDP会话、上下文探测、浏览器级CDP会话及三个origin授权；不得把所有错误都归因于内核不支持，也不直接输出CDP原始异常中的会话/地址/载荷。离线标准Chromium和临时持久化浏览器connect_over_cdp测试通过，只代表这些测试环境，不能声称AdsPower内核已实测通过。真实兼容故障需用户用已创建环境重跑取得具体阶段后定位；不因通知失败重复创建或绕过授权失败继续注册。

邀请邮件发件人邮箱可能变化，不写死；按主题筛选、正文和 Facebook 创建路径校验，动态读取 UID/token/id。多封候选需按业务名称精确筛选或停止核对，不默认选最新一封。--open-invitation 只打开入口并停在创建页。用户于 2026-10-15 明确要求增加提交：只有显式 --submit-profile 才继续填写并点击一次 Submit。保留页面，邀请完整 URL、token 及正文不输出或持久化。

注册资料从 full_name 拆分英文名/姓，密码与 email_password 相同，不新增 account_password。用户明确性别全部选 Custom；生日按执行当天随机为已满25未满50周岁，依据实际控件识别年月日顺序并回读。状态在 work/account_creation/registration 保存随机生日、身份摘要和提交状态，不存姓名/邮箱/密码。提交前持久化检查点；已有 submitting/submitted_needs_review 永远禁止再次提交，完整入口可先核对本人主页后恢复后续步骤，无法确认则停止人工核查。底层prepare默认仍阻止历史提交，只有完整恢复器显式resume读取，不允许退回prepared。选 Custom 后若出现未满足必填项则停止，不猜测补充。

Birthday文本框可能在失焦时将数字日期格式化为英文月份。填入仍依据明确占位格式，回读允许明确英文月份或ISO形式，月份映射不依赖Python locale；必须与生成日期逐项一致，未知格式、无效日期或数字顺序被交换仍停止，不绕过日期校验或注册检查点。

用户于2026-10-15授权完整断点续跑：同一environment-id --submit-profile由workflow调度，work/account_creation/workflows中原子保存有序步骤、尝试/完成状态及核查摘要，不保存原文凭据/验证码/URL。已完成图片跳过，保存中复用原分配库仅核查。2FA复用唯一现存窗口，以后续页面证据核查先前操作；关键点击前落盘，含糊不重发。仅明确已知验证码拒绝允许下次运行生成新码；否则Next在途只核查成功。密钥恢复只读指定环境备注并核对密钥摘要，备注写入不明仅按完整预期摘要回读；Done前核对完整成功弹窗并记Next完成，返回中断可从设置/Home继续。状态损坏、账号变化、窗口丢失/歧义或未知页面停止，不删记录、不重做注册、不重新初始化不明绑定。旧页面函数仍保留单次标记；恢复器仅在已核查证据后恢复必要进程内标记。下文早期关于跨进程只能人工操作的说明以本段为准；仍不授权开发执行真实业务。

双重验证入口的entry=attempting表示点击结果在途，不能因瞬间没有dialog再次调用click_two_factor_entry。workflow只读等待已知阶段，允许唯一模态空壳/账号行未就绪限时加载；阶段明确后核对当前姓名/Facebook账号行，再补记entry完成。进程重启时只有该待核查记录存在，才允许复用同环境唯一位于账号中心根路径、/password_and_security或/password_and_security/two_factor的无弹窗/未就绪页面来等待，不新建Facebook页回退或重复入口；多窗口、错误账号、超时或原账号中心丢失停止并保留尝试记录。低层入口单次页面标记保持原样，不靠删除/清除防重标记恢复。

账号中心可能在同一dialog内保留所有历史步骤，只给旧面板标aria-hidden=true，CSS仍有尺寸。2FA阶段、账号文本、输入框、错误提示及密钥候选除CSS可见外，还必须排除自身或任意祖先aria-hidden=true的节点；使用本模块two_factor_dom.active_elements统一过滤，不能仅用filter(visible=True)处理文本/label。当前成功页不得被隐藏的设置标题、账号、验证码框或旧错误阻塞，也不能靠隐藏的正确账号或拒绝提示放行。多个活动阶段、错误账号及缺少本任务提交/密钥证据仍停止，不选择最后阶段或重新绑定。

用户补充Remember Password完整卡片HTML并恢复授权自动OK，覆盖此前等待HTML的暂停。完整workflow在注册后进入Facebook、现有Facebook页面续跑以及Done返回首页时调用remember_password；提示缺失即跳过。仅在已登录Facebook地址、唯一标题、原说明及局部六层以内共同容器的Close/OK/Not Now三个活动按钮都吻合时处理，不借其他区域OK。先通过Your profile菜单唯一/me/准确姓名核对本人，再关闭菜单；排除aria-hidden的禁用副本。点击前在原工作流文件optional.remember_password写attempting，单次OK后等提示消失再记done。旧记录缺optional兼容读取，不改有序主步骤、不保存账号密码或页面；点击不明且提示仍在时停止，不重复OK/注册，已尝试但提示不在时保留原记录继续，不能据此宣称服务端保存已核实。不操作Chrome密码管理器，不新增真实业务代执行授权。

--submit-profile 提交后继续经 Your profile 头像菜单进入本人主页；菜单已展开时不重复点击头像。唯一可见 /me/ 入口姓名须与 full_name 一致，点击后核对同名标题和 Facebook 地址，保存 profile_home_opened；该状态仍禁止重复 Submit。菜单/主页无法确认时保留提交状态并停止，不重置检查点、不自动重试。真实主页结构尚未在线验证。

用户补充完整主页HTML后确认新版姓名不是heading，而是普通span置于姓名按钮中。profile_home与workflow共用profile_is_confirmed：保留旧标题版，并兼容唯一main内唯一Profile picture actions的最多六层局部祖先同时包含准确姓名按钮和唯一可用Edit profile链接；到main/整页或dialog/menu停止，不从帖子/侧栏猜身份。当前主页符合时续跑只核对，不再打开菜单；不清注册检查点或重复Submit。测试用虚构HTML，不把用户完整页面/照片链接/个人资料复制到仓库。

Move crop area内有图片视口和拖动提示两个直接div。avatar_save按含图片的唯一直接div定位并检查正方形尺寸与加载状态，不按全部div数量判断；截图时只临时隐藏无图片的提示兄弟层，避免提示盖住图像，截图后恢复。preview_ready且保留已知预览时，先与原分配图片内容核对，再单次保存，不重新上传；第三次上传的现存预览也允许保存，不能增加上传次数。workflow仅在profile已完成、avatar尝试中、图片库preview_ready且存在唯一已知模态预览时，允许读取被aria-hidden遮罩但CSS仍可见的背景主页核对身份；其他情况不放开隐藏节点。saving/saved仍只核查，预览与分配图不匹配或不明时不保存/取消/重传。

主页确认后按 Profile picture actions → Choose profile picture → Upload photo 上传本地头像。用户现已明确要求继续 Save：预览图片和裁剪区域就绪、按钮启用且无错误时保存一次，核对主页头像内容并刷新再核查。截图仅在内存处理，不落盘；SQLite 只新增感知哈希、颜色统计等核对特征、尝试次数和保存检查点，不保存照片/截图或图片 URL。默认目录为用户桌面 picture/Custom，按正整数文件名排序（1.png、2.png、10.png），不随机、不循环；分配即占用，失败不释放，同环境重试复用同图。上传预览失败或 Save 明确失败时先 Cancel、确认窗口关闭，再用原图最多重传两次，次数跨进程保存。saving/saved 状态仅核查，不重复保存；Save 超时或结果含糊不得自动 Cancel/重传。原图缺失/变化、图片耗尽、Cancel 缺失或重试用完时停止。禁止开发测试读取/分配用户真实头像或上传真实图片；只使用临时虚构图片和临时数据库。独立 avatar_upload 手动入口只操作已有环境，不重复注册。真实头像预览/保存后的页面尚未在线联调。

使用 AdsPower API 管理环境，Playwright 负责后续网页动作。新建请求不自动重试；超时或成功响应缺少环境 ID 时须核查是否已创建，不能直接再次提交。不要用测试创建真实环境。

刷新后的缩略图核对不明确时，才通过 Profile picture actions → See profile picture 打开动态照片链接补充核查；常规通过时不加此步骤。核对实际 fbid 对应的大图内容，不能仅凭链接可打开或图片加载认定成功。内容匹配后返回原主页；仍不明确或图片歧义则保留当前页面和保存检查点，不重复保存或上传。大图及截图仅在内存处理，链接/照片ID不持久化或打印。查看器 DOM 尚未真实联调，结构不符时停止。

头像核查成功后继续封面背景图：Add cover photo → Upload photo，从桌面 picture/background 按数字编号取图，保存按钮为 Save changes。cover_files 复用本模块分配校验工具但独立存 covers.sqlite3，与头像顺序和记录分离；同环境复用同图，不循环。封面预览已加载且唯一、Save changes 启用时先记 saving 再单次保存，刷新原主页核对后记 saved。用户提供的 Cancel 隐藏且禁用，不强点，不因保存结果含糊取消/重传背景。保存中或已保存重跑仅核查，失败不重做头像/注册。独立 cover_upload 手动入口只操作已有环境背景图。已获得完整封面编辑页HTML，真实保存后结构仍待用户联调，候选歧义或无法确认时停止。测试仅用临时虚构图片、临时库及网络完全拦截的离线页面。

封面节点优先使用main内唯一img[data-imgperflogname=profileCoverPhoto]，明确标记存在但未就绪不退回装饰层；多个明确节点停止。旧版无标记时沿用保守几何筛选并先排除旧来源。截图只取图像与祖先overflow裁剪容器及视口的交集，临时隐藏封面role=application相邻无图提示层，截图后恢复；按横幅比例与原分配图片有限裁剪位置核对，匹配阈值不放宽。uploading/preview_ready且原预览和唯一Save changes仍在时可核对后恢复单次保存，不重新上传；预览丢失/图像不符/未关联上传记录均停止，不自动Cancel或重传，saving/saved防重保护不变。

上述预览丢失恢复已补充分支：仅持久化状态uploading/preview_ready（尚未写saving）且当前有唯一可用Add cover photo、无Save changes/封面图片节点/拖动编辑区/加载标记/其他可确认横幅时，刷新同一主页再限时核对空白封面稳定至少200毫秒，才允许在本次用户手动重跑中重新选择原分配文件。复用原摘要、分配与最多三次上传计数，不删除/回退记录、不循环重传；原预览尚在则仍直接核对后保存。saving/saved无论页面是否空白都只核查；刷新后出现图片、状态不明或次数用尽停止。本段覆盖上一段“所有预览丢失均停止”的早期规则。

公共接口由队列对话维护，修改前说明调用方、原因和兼容影响。不能导入 invitation、billing 或 task_queue 的业务实现；需要复用 TOTP 时先协调移到 shared。

完整 --submit-profile 在背景图 saved 后继续 Your profile → Settings & privacy → Settings。语义定位、展开状态和 Facebook /settings 入口核对；地址与唯一可见main确认，旧版核对main设置标题，新版按用户完整HTML核对名为Settings的main及Find the setting you need标题/Settings search input box，加Navigation within settings侧栏的一级Settings & privacy标题和准确账号中心根路径链接，才返回settings_status=opened。只看到设置地址或页外标题不足以确认。随后点击 Accounts Center → Password and security → Two-factor authentication，two_factor_status=clicked，不代表2FA已启用。账号中心校验精确 HTTPS 域名，支持当前页/新标签页，密码与安全链接/页面核对 /password_and_security/；不固定动态CSS/账号。

当前设置页续跑要求registration=profile_home_opened且workflow已有头像/背景完成证据，再用同一设置核对函数及Your profile菜单中的唯一/me/姓名核对当前账号，关闭菜单后原页继续；不点击/me/返回主页，不因设置页存在跳过未完成图片或重复注册。账号不符、缺少记录或未知布局停止。Done后返回设置页也复用新版布局核对，原单次Back/Home防重保护不变。

继续在 Two factor 模态弹窗内核对 Two-factor authentication 标题和选择说明，只点击姓名与配置 full_name 一致且带可见 Facebook 标识的唯一账号行，two_factor_account_status=clicked。姓名不符、平台不符、重复、隐藏或禁用时停止核查；不是直接点第一行。密码复核在含 Password 标签密码框的唯一可见模态窗口中填入原注册密码（email_password），核对可编辑、值与有效性，点击同窗口唯一启用的 Continue 一次，password_confirmation_status=clicked 仅表示点击。密码不输出/持久化，不使用动态输入ID；窗口/控件不明确、输入无效或域名/表单目标不符停止。

账号选择后可能不出现密码框而直接进入Authentication app方式页。workflow需先只读等待password/method阶段再继续；已有前序准确账号选择尝试/完成证据、唯一已知模态窗口、原生twoFactorMethod/TOTP选项与Continue均核对、且无任何活动密码输入时，才允许将尚未开始的password单独记为skipped，结果password_confirmation_status=not_required；不伪造密码Continue点击。若password=attempting且方式页已出现，则按原后续证据核查为done，不能改记skipped或重新填密码。仅password允许skipped，其余主步骤仍为attempting/done；前序检查和first_unfinished将该跳过视为已处理，禁止回退/重做，并兼容读取旧记录。账号选择记录缺失、账号不符、活动密码与方式页混杂、控件无效或阶段含糊均停止，不从没有密码框单独推断可跳步。

在密码 Continue 后继续选择 Authentication app：在唯一可见模态窗口中按可访问名称核对原生 radio、name=twoFactorMethod、value=TOTP。已选中不重点击，未选中才 check，核对选中状态及同组唯一选中项后单次点击同窗口 Continue，返回 authentication_method_status=clicked。仍有密码框、控件歧义、状态不符或禁用时停止。

totp_setup 在账号中心唯一可见模态窗口核对 Instructions for setup、配置姓名及 Facebook 标识，再从 Copy key 前一文本行读取唯一可见 span，去空白、统一大小写并校验 Base32，返回 totp_key_status=read 和隐藏默认展示的 TotpSetupKey 内存对象。缺失/重复/无效文字、账号不符或结构不明停止。所有先前点击各自单次保护，含糊不重试；失败保留页面和检查点，不重复注册或图片保存。

profile_remark 在已持有的环境锁内按创建/调用时的精确 environment_id 读取当前 AdsPower 备注，保留原文，非空原备注末尾不是 | 就补上，再追加规范密钥和结尾 |；末尾已是同一密钥时不重复追加，仅补缺失结尾。写入前重读确认未变化；只 POST user_id/remark，写入后完整回读一致才返回 remark_status=verified，写入含糊只回读，不重发。用户明确授权密钥持久化到该 AdsPower 环境备注，覆盖此前仅内存约定；不新增本机明文文件/日志/截图/剪贴板或配置。

验证码填写底层函数保持只填码边界，完整流程按下段最新授权继续 Next。只有备注 verified 才调用 totp_code：再次核对设置账号与同一密钥，单次点击 Enter code；限定正确账号及标题的唯一模态窗口，通过 Enter code 标签核对唯一可编辑 type=text/maxlength=6 空输入框与 Next 唯一存在。用本模块标准库 RFC6238 SHA-1/30秒生成六位码，剩余不足8秒则限时等待下一轮；就绪后重新取时间、填入一次并回读/核对有效性，保留前导零。填入后必须仍在同一验证码页；页面异常、超时或已过期只停止核查，不重填、不点击 Next，不宣称绑定或2FA启用。验证码只在内存使用，不返回/输出/持久化。单次页面标记防止点击或填写结果含糊后重复操作。没有复用其他业务TOTP或改变共享接口；真实运行仍由用户手动执行，实际页面仍待用户联调，独立图片入口保持原行为，不增加开发代执行授权。

验证码填写成功后由独立函数单次点击当前弹窗 Next，完整流程按下段最新授权继续 Done。完整流程只有 totp_code_status=filled 才调用 click_totp_code_next；要求本页本次填写成功标记，重新核对账号/页面、输入值与该密钥和原周期生成码一致、输入有效且 Next 唯一可见启用。等待启用后再核对原周期和至少3秒余量；过期或临近过期停止，不自动重填。点击前设置独立标记，点击超时也不自动重发；点击等待上限不超出有效期余量。返回 totp_next_status=clicked 只表示点击调用完成，底层Next函数不处理后续页面；完整流程继续下面Done，不推断最终启用结果。标记只含周期整数，不存密钥/验证码，不增加独立CLI、共享接口或开发代执行授权。

Next后由独立函数单次Done，完整流程按下段最新授权继续返回首页；用户已补充完整弹窗。totp_done.click_totp_setup_done要求本页Next成功标记及完整流程totp_next_status=clicked，按唯一可见模态dialog中的标题Two-factor authentication is on、当前姓名/Facebook和验证器说明核对；拒绝仍有验证码/密码/无效输入或Next/Copy key按钮的窗口。唯一可见启用Done点击前独立标记，含糊不自动重试，返回totp_done_status=clicked，底层Done函数至此返回；成功后设置同页布尔标记供返回步骤核对。不只凭Done报告最终启用成功；无独立CLI、配置、凭据存储、共享接口或开发代执行授权。缺少必要页面内容时直接向用户索要，不猜标题/结构。

用户最新授权Done后点击Back to Facebook Settings，再点击Home回到首页并停止。return_home.return_to_facebook_home要求同页Done成功标记及流程totp_done_status=clicked；按准确名称核对唯一可见启用返回按钮，等待Done消失后单次点击，核对Facebook /settings地址、main及设置标题。账号中心同页返回时使用当前页；若页面自身关闭独立窗口，只使用调用方预先保留的原设置页，不扫描其他标签页、不主动close。核对唯一可见Home链接目标为HTTPS Facebook根路径且同页打开，单次点击；以根路径、唯一main、Your profile按钮及Home链接确认首页，返回实际页面及facebook_home_status=opened后停止。两次点击前各自标记，失败保留页面/检查点，不自动重试或重新注册。无独立CLI、配置、共享接口、生产变更或开发代执行授权；实际页面待用户手动联调。

公共浏览器控制已修复new_page返回内部对象的问题：shared.browser_control使用当前固定Playwright的同步映射器包装Page/Handle等结果，参数/截止时间/超时脱敏不变。新建标签页后必须是同步API对象，回归不可只mock bounded_browser_call；tests/test_browser_control.py以离线真实Chromium覆盖new_page→bring_to_front及webmail已有环境衔接。创建后控制失败时先检查注册状态，prepared才可用已有环境入口继续，禁止重复创建或删除检查点。

正式运行凭据来自外部配置或后续共享表格 API。用户已明确要求临时在 profiles.py 顶部的 PROFILE_CONFIG 直接填写测试参数；仓库只保留空值或虚构资料，本机真实填写内容不能提交。不打印载荷、备注、API 返回原文或底层异常。除用户明确要求的 AdsPower 当前环境备注外，未来新增凭据持久化须使用加密存储，不能把账号资料存到本机明文任务库。

离线验证使用 .venv-webhook/Scripts/python.exe，主要测试 tests/test_account_creation*.py 及模块边界。所有网页测试拦截网络请求，只使用本地虚构 HTML；注册测试不能实际 Submit 真实账号。结束时更新本模块进度；本机生产保持暂停。
