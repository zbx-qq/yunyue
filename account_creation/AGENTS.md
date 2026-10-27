# 账号创建模块

2026-10-26用户交出本地指纹浏览器账号：已仅停止并停用local节点（enabled0/stop_now1），当前本地个号在途0，AdsPower local-active核实2个窗口关闭后剩0；原环境/断点保留，未注销或删除账号。不得自行恢复local领取/运行，后续需用户针对本机明确授权。node19/node78及.201独立补采未停止；本地服务可只读待命，但不能再开窗口。

2026-10-26后续运行：用户已手动启动上述374候选，个号与独立广告ID均运行。旧停止占位已核对处理，383/380/381/382仅关闭各自旧任务窗口，379确认原已关，recovery.window_closed0归零，.78恢复3任务，其他旧批自然收尾再按3。保留DONE人工保护及全部业务断点，未重跑这些DONE窗口。当前运行不构成未来修改后自动恢复授权。

2026-10-26停止后名单清理补充：用户询问是否能直接启动，已重新读取全表并清理旧队列；57条DONE设为禁止个号续跑的人工核对（原失败/断点不改，关闭不明只保留close规则），其中35条移出waiting，含339。现只剩374条有原环境/载荷、个人未完成且Sheet为NEW的waiting。仍enabled=false/recovery_enabled=false、三节点stop_now1、在途0；未代为启动，等待用户点击上方“启动已准备任务”或明确启动命令。ad/Page开关保持，详情见最新queue进度。

2026-10-26用户最新停止指令：个号重跑已停止，原三机stop_now=1、enabled=false/recovery_enabled=false、在途0；完成核对前和之后均不得自行启动，必须等用户新命令。广告ID补采维持运行、主页维持暂停，本次禁止用全局stop误停独立队列。核对发现表格DONE57条仍在中央旧失败/待跑记录（含339），NEW中374候选、56已有个人完成证据、14人工、8缺原任务；核对清单仅整理，未重新排队或伪造完成，旧队列保持停止。详见docs/status/queue.md最新记录。

2026-10-26最新ID规则：用户明确删除“页面当前选中广告账户ID与网址核对”。ad_account_id.collect不读或点击账户选择控件，只从最终官方广告设置URL的唯一非空数字act参数保存ID；导航仅等待commit，加载超时但URL已有效仍可采集。保留邮箱与原环境绑定、原租约、官方HTTPS地址/参数校验和已采ID保护。此采集模块已同步本机及.78/.19后续子任务、.201；原个号/主页本人核查不变，补采部署后保持暂停，20条相关页面读取/选择核查失败仅重排待用户启动。

2026-10-26最新补采规则：用户明确取消独立广告ID补采的本人主页核查，只需表格任务邮箱与原环境备注邮箱一致后直接进入广告管理页面读当前选中ID并与act核对。独立补采调用collect(retry=True,restore_login=...)；登录回调显式require_profile=False，不访问/me或检查姓名/头像控件，仍仅恢复原账号登录。默认个号续跑/主页业务的本人核查不变。本次已暂停、更新.201并保留暂停，不自动重跑；原9/10/11/12/22/108六条主页门槛失败仅重新排队。

2026-10-26原账号登录恢复：login_recovery只用原注册邮箱/密码，在Facebook唯一同域POST表单单次提交；原账号本人主页核实后继续既有断点，不重新注册、重置密码或重配2FA。当前明确的身份验证应用挑战可使用与原邮箱绑定的原密钥；无可信密钥、密码被拒、人工验证或身份不符即停。按原job/补采lease持久化防止本轮重复提交，记录不含凭据。已核实广告ID优先直接交付。个号后续任务装配及独立补采已接入，本次部署后补采保持暂停，用户手动启动；不授权重跑或停止原个号任务。

2026-10-26三队列：统一节点personal_only只完成个人步骤，正常及已注册失败路径关窗前尝试ID，主页由独立队列处理；原断点和批量指纹不变。关闭预算四次耗尽后finalize_failure不再第五次关闭。部署不恢复业务，.13用户已暂缓，Google主页写入能力待发布，详见docs/account-pipeline.md。

2026-10-24用户明确删除5分钟等待及额外2轮自动恢复：一轮内仍15秒追加3次，失败保存证据/关窗后停止自动业务和跨轮关闭；仅用户明确点击重试才再执行。历史延迟waiting改为manual并保留原任务、环境、断点、证据和次数；不限制用户明确重试的累计轮数，关键不明提交保护不变。覆盖下文相关旧策略。

2026-10-24账号导航兼容：线上只读确认按钮由Your profile变为Account, your profile，SVG仍叫Your profile；首页Shortcuts本人入口为profile.php?id数字ID，无/me/链接。新增profile_navigation统一精确匹配两种按钮及受限本人链接；Remember Password可在唯一Shortcuts本人链接精确核对姓名后点原卡片OK，未匹配时保留原菜单核查。本人主页/设置/返回首页/公共主页入口及最终核查统一使用兼容定位，不放宽姓名、唯一性、域名、target或ID检查；已知账户菜单还须匹配限定名称及账户控件。不明提交、单次OK及业务检查点保护不变。用户授权停止新领取并让当前批收尾，开发完成不自动恢复或重跑。

2026-10-23三机恢复补充：recovery.py只由统一节点显式装配，保存原检查点/失败画面后关闭失败窗口，原环境和登录态不删；可恢复状态依旧通过原workflow核对账号、跳过已完成步骤，2FA及主页向导不明提交转人工，不清断点重建。额外最多2轮/300秒仅为跨轮调度，原轮内15秒追加3次保持。BatchResult末尾新增可选recovery元数据，旧调用兼容；close_completed改为一次stop后最多6次查询确认，未重发stop。旧手动批量入口仍保留失败页面，不自动采用统一恢复。

2026-10-23三机最新参数：MAX_ACTIVE_TASKS=3，每机最多3项，三机合计9项；原15秒重试/最多追加3次、整批结束10秒、15秒开窗错峰保持。统一调度通过可选coordinated_images回调指定头像/背景文件名和摘要，原独立图片入口默认行为不变；已有环境继续原文件和全部断点。调度器、H5、持久化归属位于task_queue/account_cluster*，详见docs/account-cluster.md。仅部署基础服务，不能据此启动生产或重跑账号；覆盖下文四窗口历史约定。

2026-10-23头像续跑补充：仅profile已done/avatar=attempting且原图片reserved或cancelled时，核对同账号背景后允许关闭唯一空闲Choose profile picture选择窗口；必须无已选文件/预览/Save/Cancel/进度，再等消失及本人主页确认，继续原图片。上传/预览/保存中未知窗口不关闭，原分配、预算、注册和Save防重不变。288仅通过原生产队列恢复原环境，不额外突破当前并发上限。

2026-10-23最新调度授权：同时执行上限及每批数量为4；本批全部结束后仍等待10秒，业务失败/关闭核查重试等待15秒、首次加3次预算不变。生产Service.choose与指定行入口同步复用batch常量，原15秒开窗错峰、API冷却、原环境及全部断点保护不变。本次仅修改并离线验证，不启动任务；覆盖下文早期3项/20秒约定。

2026-10-23用户授权超尺寸图片生成常规等比上传副本：avatar_files对2500万至6400万像素有效单帧图片仅在内存缩至最长边2048，原文件和原SHA256分配摘要保持；小图原字节上传，CoverStore同用。20MB/格式/解码/帧数及6400万源图上限仍停止，不跳过、不改游标或原环境断点。此次已停止生产并禁用自动启动，开发完成不能恢复服务；需用户后续明确启动指令。

开始工作先读根目录 AGENTS.md、docs/architecture.md 和 docs/status/account_creation.md。

2026-10-22新版填后状态补漏：用户提供姓名填写及Brand输入后的HTML，姓名label实际为Page nameInput Page name is valid.，_PAGE_NAME_LABEL增加该精确成功文案并仍拒绝invalid/未知/附加字段。新版输入框还以aria-hidden span镜像当前Brand文本；_category_has_unselected_content只在未选分支排除非列表内、内容等于当前输入的镜像，保留原文本/其他类别拒绝，并显式拒绝已有list/listitem。准确Brand option、所关联下拉、已选项及单次选择保护不变。仅离线核对和代码修复，不重跑真实任务；不把无CSS的空白/静态HTML通过当作真实填后React流程已通过。

2026-10-22已收到135新版Brand下拉与选中区域HTML。下拉仍为带suggested searches名称的listbox/准确Brand option，已选仍为Selected values单项、CSS可见但aria-hidden的Brand文字、Remove Brand按钮及空值/收起的Search category；原Brand规则无需额外放宽。提供的空表单及下拉HTML配合按已选片段语义重建的无用户数据离线事件核对通过，连续prepare两次仅点击一次准确Brand，无其他类别/创建提交。此前四处兼容保留，真实任务未重跑，实际React交互及后续向导仍以用户运行核验为准。

2026-10-22用户授权先兼容135新版表单的四处差异，暂不重跑：姓名同时识别Page name及原必填标签，类别同时识别Search category及原Category(required)，仅Search category新版可缺省Bio（内部tuple第三项None），原旧版仍要求Bio。提交定位及真实点击事件监视同时接受Create a Page/Create Page，仍限定原main且唯一可用，不匹配其他创建入口。prepare/复核/明确拒绝结束均兼容缺省Bio，未知textarea仍停止；新类别标签仅作字段名称兼容，Brand下拉/已选项结构、单次选择及严格Brand核查不变。真实新版Brand结构等待用户补HTML，测试继续使用明确标记的原虚构Brand fixture，不能宣称新版全流程已在线验证。

2026-10-22用户补充近期尝试过多的新提示措辞：Cannot create Page: You have made too many attempts to create a Page recently. Please try again later. 映射原too_many_pages，沿既有明确拒绝处理，捕获后停止Create Page重新点击并按无法创建主页回填编号/日期/Page，E不动；短暂提示锁存及隐藏节点排除保持。不增加终态种类或Google接口，开发不重跑任务。

2026-10-22用户纠正Create Page重试含义：是首次点击后最多追加三次真实点击，不是三次只读核查。本次批量execute_with_retries预算内，submit=attempting先核查当前Step1/明确平台拒绝；仍为原姓名/Brand的有效创建表单才允许重新调用Create Page点击，每轮至多一次，失败沿原20秒间隔进入下一轮。page_submit_fallback分别统计实际点击调用与提交后失败，两者四次且到最后一轮才截图并结束为无法创建主页，前置/其他阶段/只读检查不能充数。已经Step1、明确拒绝或终态不再点；注册、图片、2FA、向导Next/Done及环境创建的保护保持。submit_page_creation新增可选retry=False兼容参数，仅显式批量上下文可使用retry=True，不清除原持久化或页面标记。覆盖下文Create Page尝试后永不再点及“三次核查”的旧约定，开发不重跑任务。

2026-10-22用户新增Step1未确认结束规则：本次自动执行内，Create Page提交已尝试且首次加三次续跑核查仍未确认Step1，在最后一次原环境锁内截图到C:\Users\Admin\Desktop\工作日志，截图成功后保存step1_unconfirmed_after_retries、截图绝对路径及首次结束日，按既有无法创建主页回填F/G/H，E不动。新增page_submit_fallback以ContextVar传递本次重试预算，仅计合格的提交后失败，不把注册/2FA/准备、初复核/最终复核/检查点或监视初始化失败计入；已有Step1或后续步骤不套用。截图/状态保存失败保留失败；不会重复提交、新建环境或伪造主页ID/verified。原workflow增加可选screenshot字段，旧记录缺省None，原两种平台明确拒绝仍按原规则结束。成功后仅按原关闭/补回填流程恢复，不重截或重做业务。覆盖下文“仅两种明确拒绝能结束”的历史限制；开发禁止重跑/启动任务。

2026-10-22 Create Page提交过程新增固定事件日志：page_submit_log按原workflow文件摘要保存到work/account_creation/workflows/page_submissions/<摘要>.jsonl，终端同步显示；区分准备、初次复核、检查点落盘/监视启用、最终复核、点击调用/页面真实点击事件、等待Step1/平台提示及结果落盘。page_creation.submit_page_creation可选trace回调只供本包装配，默认兼容；page_workflow接入记录。事件未观察到/监视丢失不等同请求未发或服务器无响应，不能据此重发Create Page。短暂明确拒绝仍仅原两种可结束回填，其他创建错误只记录固定分类并失败；不保存错误原文、请求/响应正文、URL、凭据或姓名。自动续跑保留原提交诊断，旧无日志任务不补造点击证据；原环境防重、三条一批/十秒及20秒追加三次机制不变。开发不重跑任务。

2026-10-22最新批量调度：MAX_ACTIVE_TASKS=3、BATCH_PAUSE_SECONDS=10。默认每批最多3条，本批全部返回最终结果（包括原重试和关闭重试）后等待10秒再领取/准备下一批；中途空出的名额不补下一批。末批不足3条照常处理，有限清单结束不额外等待。显式workers只允许1至3且不能绕过每批3条的屏障；本批原15秒开窗错峰、API限速、20秒/追加3次重试、原环境防重及失败保留均不变。work/run_sheet_batch.py复用同一调度并输出批大小/间隔。覆盖历史最多6项和完成一条补一条的说明；开发不启动任务。

2026-10-22最终主页核查兼容：Edit profile允许原链接及新版无href按钮；同一局部页头姓名允许原按钮或标题，不能扩大到主区域凑身份。All/Posts允许两种根资料标签，活动候选仍须唯一且已选中。无href按钮不点击取ID，保留当前URL、根标签、About、其他资料链接及Ad Center数字ID交叉一致；链接型编辑入口仍验证about地址/ID。Done已尝试的原断点仅核查当前结果，不重发Done/Create Page。开发不重跑真实任务。

2026-10-22 Step1新增当前主页创建成功浮动提示处理：click_contact_setup_next在Next启用后，按当前主页名称及完整was created提示查找，最多单次点击其局部Close/Dismiss，确认提示已隐藏/移除后复核Step1再点Next。不随机点击空白处、导航关闭按钮或刷新；提示不存在直接继续。关闭结果含糊只核查消失，不重发；失败附page_created_toast固定诊断并禁止Next。其他步骤与重试规则保持，禁止因此重跑真实任务。

2026-10-22用户最新要求Step3至5沿用按步骤编号直接继续：Step 3 of 5→Skip、Step 4 of 5→Next、Step 5 of 5→Done。只保留Facebook域名、唯一活动Page creation form、准确步骤以及本区唯一启用按钮，等待后复核步骤。删除WhatsApp标题/号码/区号/Get code状态、受众标题/姓名说明/好友表单、通知标题/姓名说明/开关结构及状态快照等门槛；不填写或修改可选内容。保留full_name参数与辅助tuple返回兼容、原任务身份衔接、点击前防重标记和持久化attempting；最终主页核查及其他重试机制不变。本条覆盖下文旧Step3至5逐项检查及“未改”历史说明；开发不启动或重跑真实任务。

2026-10-22用户最新要求Step2同样只检查Step 2 of 5，再点本区域唯一启用Next。_customize_setup_main只保留Facebook域名、唯一活动Page creation form和准确步骤，不再要求Customize标题、Pages可选表单、图片/Action Button标识或file控件；实际Action Button文案变化不应阻断。等待Next后复核步骤，保留原任务身份衔接、单次点击和断点不重发，不操作图片或行动按钮。覆盖下文旧Step2逐项检查说明；Step3至5未改，开发不重跑真实任务。

2026-10-22用户最新要求Step1只按Step 1 of 5判断步骤并点本区域唯一可用Next，不让可选资料检查阻断。_contact_setup_controls保留Facebook/唯一main/Step1及原创建成功姓名证据，删除Contact/Location/Hours标题、可选表单/六字段空值、区号及营业时间快照检查；不填写或修改这些资料。原tuple返回保留、第二项为None。Next等待后复核步骤和原任务证据，单次点击与持久化attempting/未知不重发保持；不改变Step2至5。此要求覆盖下文旧“空白资料/默认选项都须核对”约定，开发不点击或重跑真实任务。

2026-10-22最新例外：用户要求Create Page明确提示账号太新（1小时后）或近期创建过多时，也完成当前个人账号任务，表格回填编号/日期并另列写“无法创建主页”，不继续创建或延后重试。page_restriction在提交前安装临时观察器，提交checkpoint保存后启用，捕获短暂准确提示且只保留首个原因；限定原主页表单与姓名/Brand，未知提示/网络/未核查结果仍失败。原workflow保存restriction与当日日期，保留submit=attempting不伪造verify/page_id；批量v4和账号队列v3保存page_creation_result，适配器可选返回同字段，补回填不重做业务。旧记录默认空，不改旧日期。Google脚本需发布新版，H列结果只允许固定“无法创建主页”，status不动。开发禁止重跑真实任务或迁移真实库。

公共主页已正式装配（2026-10-22，覆盖下文历史“尚未接入”说明）：用户要求接入。新增page_workflow，在原环境锁内接Workflow本人home完成后，按既有DOM步骤创建公共主页并核对实际ID。生产Workflow明确require_page_creation=True；原workflow JSON新增page_required/page_creation有序步骤和数字ID，保留原身份/注册/图片/2FA摘要。旧版未完成任务接新步骤，旧版home或批量已完成任务只保持原收尾/日期，不自动补建。每步尝试先落盘、完整目的页证据才done；Create Page借原checkpoint回调先存submit=attempting，只凭Step 1实名成功提示确认。attempting重跑只核查，不重发Create Page/Done或重开入口，原页未变化或候选丢失/歧义停止。公共主页恢复不调用注册/图片/2FA恢复，不重新分配已完成图片。Done后首次可靠ID即保存，verify恢复匹配原ID且禁止重复头像点击；最终ID/verified/北京时间首个成功日原子保存后才允许原批量完成及关闭。WebmailLoginResult末尾增加page_creation_required/page_creation_status/page_id；队列适配器字段、表格status、共享接口与生产运行授权不变。只做离线测试，不启动真实任务、迁移真实库、改清单/备注或提交上传。

公共主页最终页面核查（2026-10-22）：用户已提供Done后主页与头像菜单。新增独立page_result.verify_created_page(page, full_name, expected_page_id=None)，仅核对已知HTTPS Facebook /profile.php资料地址、创建向导消失、Page profile content/Page navigation、Manage Page及局部页头/侧栏姓名；当前URL、All/About及同组资料标签、Edit profile和Ad Center路径必须提供同一数字ID。头像未展开最多点击一次，已展开只读核对Your profile菜单/me/姓名、See all profiles并复核主页身份；不切换身份、导航、重发Done/Create Page、读脚本或图片猜ID。原记录已有ID时须传入比对，差异停止。返回page_creation_status=verified/page_name/page_id/page_url，不能单独证明创建时间或本次新建，不返回账号任务completed/日期、不改业务状态。21项离线测试通过；尚未接环境锁/持久化创建记录、workflow/批量/队列，不执行真实任务，用户资料/完整DOM不入库。

公共主页创建后第五步（2026-10-22）：用户要求通知选项保持默认，直接Done。click_notification_setup_done(page, full_name)限定Facebook域名、唯一活动Page creation form、Step 5 of 5/Stay informed about your Page、含预期主页名称的介绍及Pages表单，按准确名称只读核对两个原生checkbox/role=switch的实际checked与aria-checked一致并记录当前值；不固定改为开启/关闭，不调用开关写入API。等待本区唯一启用Done后复核步骤、姓名和两个值，变化/歧义停止，不恢复或覆盖；单页尝试标记先于点击，结果不明不重发，仅返回clicked。13项新增离线测试通过。Done后的页面/最终成功证据仍待用户提供，尚未接workflow/批量/队列、真实持久化断点或新完成判定，不执行真实任务。

公共主页创建后第四步（2026-10-22）：用户明确不邀请好友，直接Next；附件实际为无好友列表的Add friends later界面。click_audience_setup_next(page, full_name)限定Facebook域名、唯一活动Page creation form、Step 4 of 5/Build your Page audience、含预期主页名称的Grow说明及Pages内Add friends later to help grow your Page标题。只读核对后等待本区唯一启用Next，再复核步骤/姓名/已知界面并单次点击；不点Previous/Learn more或邀请入口，不选择好友。隐藏副本排除，错名/未知邀请界面/重复/禁用停止，点击前同页标记防重，clicked不表示Step 5或向导完成。新增10项离线测试通过；未接workflow/批量/队列、真实断点或新完成判定，不执行真实任务，后续等待Step 5页面。

公共主页创建后第三步（2026-10-22）：用户明确不绑定WhatsApp，直接Skip。click_whatsapp_setup_skip限定Facebook域名、唯一活动Page creation form、Step 3 of 5/Connect WhatsApp to your Page和Pages表单，核对WhatsApp number为空、Get code未启用及国家区号；不填/清号码、不发验证码或点击其他控件。等待本区唯一启用Skip后复核步骤/号码/区号，异常停止，同页尝试先于单次点击、结果不明不重发，clicked不代表Step 4或向导完成；跳过后确认弹窗/页面待用户提供。身份须沿用前序已核对创建记录，当前仍未接workflow/批量/队列、真实断点或新完成判定，只做离线验证，不执行真实任务。

公共主页创建后第二步（2026-10-22）：用户要求主页头像和封面都不上传，直接Next。click_customize_setup_next限定Facebook域名、唯一活动Page creation form、Step 2 of 5/Customize your Page、Pages表单中的Add profile picture/Add cover photo/Add action button及两个空原生file控件；只读隐藏file数量，不调文件选择/拖放/原图片分配上传、不点行动按钮。Next等待后复核当前步骤和空文件，有待上传文件或未知结构停止，不清空或重发；同页尝试标记先于单次Next，clicked不表示Step 3或创建结束。该页无可靠主页姓名，完整装配必须沿用前序同一创建身份/状态，当前仍未接workflow/批量/队列或新成功判定。只开发和离线验证，不启动真实任务；后续等待WhatsApp步骤。

公共主页创建后第一步（2026-10-22）：用户要求联系方式、地址等不填，直接Next。click_contact_setup_next限定Facebook域名、唯一活动Page creation form、Step 1 of 5、Finish setting up your Page及包含本次主页名称的完整成功提示；核对Pages内Contact/Location/Hours与六个空白联系/地址控件，不填写、不清空或覆盖。国家区号和营业时间保持现状，等待唯一启用Next后复核步骤/身份/空白字段及原选项，单次点击并保留同页防重标记，clicked仅表示调用完成。资料非空/状态变化/未知结构停止，不重发创建或Next，不把第一步成功提示当成向导完成。没有接workflow/批量/队列或新状态库/完成日期，不操作真实环境；后续等用户提供Step 2页面。

公共主页表单阶段（2026-10-22）：prepare_page_creation_form仅在status=prepared且未提交时，限定/pages/creation/左侧Page creation form内Pages表单按标签填当前个人姓名、简介空白，输入Brand并点唯一建议列表中准确Brand选项；不取近似项或第一个候选。用户已补充已选结构：类别内唯一活动Selected values列表和唯一listitem须同时含CSS可见准确Brand文字及唯一活动Remove Brand按钮（兼容空白），只读核对该项自身aria-hidden显示文字，不放开其他隐藏控件或点击删除；外围Brand added/输入有效性提示不算类别。搜索清空收起、字段有效且按钮唯一启用才ready，未知/重复结构停止。submit_page_creation要求从原持久化记录传入prepared和可靠checkpoint('submitting')，调用方须持有环境锁；回调失败不点，结果不明不重发，只返回submitted_needs_review。当前仅提供强制回调契约，没有接实际状态库、workflow/批量/队列或新完成判定，不得用空回调跑真实业务。用户真实资料/DOM不入库，开发仅用虚构页面和检查点测试。

公共主页第六步（2026-10-22）：click_get_started只处理用户提供的Create new Page介绍区，依据准确标题最近的含Get started链接的div定位，核对介绍文字、Back/Close和官方Facebook Page Terms入口，再按role=link点击Get started一次。真实href必须是HTTPS Facebook /pages/creation/同页非下载链接，忽略动态query值，等待启用后复核；隐藏旧副本、外部同名链接、错目标/打开方式或未知结构停止，同页尝试标记防重。clicked不表示后续表单就绪。当前六步未接完整workflow/批量/队列/状态库或新完成判定，后续等待主页名称和类别等元素，只开发离线测试，不运行真实任务。

公共主页第五步（2026-10-22）：用户提供Public Page已选中的窗口及Next。click_public_page_next复用只读创建类型/单选框核对，确认Public Page实际checked和aria-checked为true、另一项未选，再点击同窗口唯一活动启用Next一次；排除aria-hidden禁用旧副本，不点span，不调用选择函数改选。等待Next后再次核对窗口和选择，点击前单页尝试标记防重，结果不明不重发；clicked不表示后续页面完成。当前共五步仍未装配workflow/批量/队列、持久化创建断点或新成功判定，不启动真实任务，后续等用户逐步提供元素。

公共主页第四步（2026-10-22）：用户提供Public Page尚未选择的radio，只授权开发选择，暂不点Next。select_public_page限定唯一活动Create模态窗口和已知问题标题，以label内准确Public Page及说明定位原生radio，核对另一label为Upgrade your existing profile；未选才check，回读原生checked和aria-checked=true、另一项未选中后返回selected，已选中只读通过。隐藏旧副本排除，状态冲突、重复/未知结构、禁用及结果不明停止；同页尝试标记防重发。当前四步仍未装配完整workflow/批量/队列或新完成判定，持久化断点与创建提交留待后续逐步实现，不操作真实环境。

公共主页逐步开发补充（2026-10-22）：第三步click_create_page_entry在唯一活动Select profile标题最近的含列表div面板内，核对Back to previous menu、唯一与full_name吻合的currently selected个人账号及列表项内唯一启用Create Page按钮，再单次点击入口；等待按钮后复核姓名，隐藏副本排除，错误/重复/禁用均停止，点击前记同页尝试且结果不明不重发。该入口不是最终创建表单提交，clicked只表示调用完成，Public Page选项及后续页面待用户继续提供。当前共三步均未接workflow/批量/队列、持久化创建断点或新完成判定；原有运行行为保持，开发只做离线验证。

2026-10-22用户开始逐步提供公共主页创建元素。目标位置为2FA完成并返回本人首页之后、全流程完成日期及关闭环境之前。page_creation.open_profile_menu确认Facebook根路径和首页主体，按唯一活动Your profile按钮及aria-haspopup=dialog/aria-expanded打开菜单，已展开不重复点击；expanded仅表示按钮展开。第二步click_see_all_profiles(page, full_name)核对已展开头像、唯一活动Your profile对话框及其中唯一/me/姓名与当前个人账号一致，再单次点击该对话框唯一启用See all profiles按钮；隐藏副本不参与、不点内部span。返回clicked仅表示点击调用完成，后续选择页尚待用户提供；单页尝试标记在点击前设置，结果不明不重发。两步尚未接入workflow/批量/队列、变更原完成判定或增加CLI；完整创建及持久化防重留待后续逐步开发。只用虚构离线页面，不自动操作真实浏览器，用户完整DOM不入库。

2026-10-22用户要求同时执行上限为6，且禁止修改后自动启动任务。batch.MAX_ACTIVE_TASKS=6覆盖此前默认不设容量上限的约定；保留workers=None的独立进程和开窗15秒节奏，满6项时不准备/领取下一项，已有任务最终结束才释放名额，20秒重试等待期间仍计入6项。显式旧workers模式仅接受1至6。重试次数、原环境及断点、成功关闭和失败保留窗口策略不变；限制的是同时执行任务，历史失败保留的闲置窗口不自动关闭。

2026-10-22用户授权补齐通知请求和遮罩处理，但禁止开发时重跑。后续业务运行在原CDP授权后，经SystemInfo核实当前唯一浏览器PID，只对该进程中准确Facebook域名、Show notifications及唯一Allow/Block的原生请求使用UIA Invoke；网页Document内仿造控件不作为原生候选，不按桌面坐标或当前焦点操作。必须回读原生请求消失且Notification.permission=granted，才单次关闭名称Push notifications request、原通知说明及唯一Close均匹配的网页遮罩，再确认遮罩消失、业务区域解除隐藏且不再被覆盖，才处理记住密码/后续步骤。新建与续跑共用门禁，读取失败/未知请求/歧义/仍遮挡则记录固定诊断并停止，不强行移除DOM、不刷新或重做注册。Windows需pywinauto及可读的交互桌面；测试只用假UIA与离线页面，不读取/操作真实窗口。

2026-10-20用户授权头像和背景图按数字顺序循环分配，覆盖早期“图片用完停止、不循环”的约定。两类图片独立循环，最后一张之后的新环境从当前目录第一张开始；已有环境始终保留原文件/摘要/状态/重传预算，不因新一轮循环重新上传或保存。AvatarStore共用分配工具升级图片库至v3，事务保留旧分配并解除跨环境文件唯一限制，各目录pool_cursors保存位置；v1/v2以原最大数字编号接续，分配和位置同事务提交，预检查/同环境重试不推进。目录空、图片损坏、重复编号、原图改变、循环位置损坏仍停止；不删除原索引或清空检查点。CoverStore使用独立库和位置。开发只操作临时图片/数据库和离线页面，不迁移真实分配库、执行任务或恢复生产。

用户于2026-10-16要求任务错误停止20秒后自动续跑，并确认上限3次；按首次失败后追加3次实现，最多4次执行。batch.run_batch默认worker改为execute_with_retries，逐次调用原execute_account，失败/close_pending等待20秒后再核查同一环境、配置、token和全部原断点；不重新prepare/create/分配图片，不放宽关键操作结果不明不重发。成功立即结束，耗尽打印上限，汇总每行仅一次；关闭失败仅重试关闭，业务completed不回退。review、state、准备/创建不明、token失效及进程中断不自动接管/重建；预算仅在本次人工批量启动的单项进程内计数，后续人工重新启动有新预算，数据库格式/配置fingerprint不变。等待前原execute_account已释放锁；默认独立进程不阻塞其他任务。_WindowOpened首次窗口未打开就失败时发None释放协调器等待，之后不重复发通知；已打开则仍只发一次时钟通知，15秒公共窗口冷却保护所有后续重试。旧--workers容量限制不变，独立webmail/图片入口不新增外层重试。开发只用临时库/假业务/离线页面，不能因此自动运行现有批量或恢复生产。

用户于2026-10-16授权记录背景图核查失败的具体原因，保持保存中/已保存只读核查，不重复上传或Save。cover_upload复用api_diagnostics白名单，区分文件/入口/文件选择/预览/保存按钮/保存栏消失/刷新前/刷新/刷新后编辑栏/刷新后图像/检查点阶段，原因包括main缺失或不唯一、图像缺失/隐藏/未加载、可视尺寸或比例不符、视口覆盖不足、多个候选、仍为旧图、截图无效/超时/失败、特征损坏/不匹配、原图不匹配、页面失败提示/变化、HTTP错误和检查点写入失败。使用原批量diagnostic字段，终端、--status和背景图独立CLI显示同一固定说明，不存原始异常、DOM、照片/控制URL或图像特征；不改数据库格式、不补造旧失败原因。保持全部原图像阈值、刷新次数、保存中状态、防重及未知结果不重发；saved只在全部原核查通过后写入。开发只用临时记录和虚构离线页面，不代运行真实账号或改真实状态。

用户于2026-10-16最新授权：头像和背景图上传、保存、核查期间持续保持个人主页最顶端，覆盖此前图片仅按需回顶的要求。page_scroll.keep_profile_at_top作用域装饰器接入头像上传/保存/只读核查及背景图上传保存/只读核查；嵌套调用共享一个保持逻辑，刷新domcontentloaded后重装，滚动事件/动画帧/定时回查仅将document及主页main本身/祖先纵向滚动归零，保留横向位置、侧栏及弹窗内部滚动。弹窗遮蔽底层main的aria-hidden不解除保持，头像大图页暂停，返回原主页后继续；结束或异常清理监听和定时器，不注册永久init_script，不影响后续设置/2FA。无法确认保持时停止并保留原记录；背景图使用固定cover_scroll/cover_scroll_failed诊断。原图片阈值、刷新次数、保存前检查点和结果不明不重发不变，saving/saved仍仅核查，完整workflow已done图片仍跳过。设置导航Your profile、Settings & privacy、Settings（含设置续跑）继续通过find_with_top_retry仅在零个活动可见入口时限时等加载、回顶一次重查，不以回顶重发点击；禁用/重复/错地址及未知点击结果保护不变。开发仅离线验证，不代执行真实账号或改真实状态。

用户于2026-10-16提供设置页的新账号中心卡片：显示Accounts Center，但链接aria-label为See more in Accounts Center。settings_navigation._accounts_center_links统一兼容旧Accounts Center前缀及准确的新名称，供侧栏设置页核验和security_navigation进入账号中心共用；排除自身/祖先aria-hidden=true副本。保留设置页全部原main/侧栏/标题/搜索标识、HTTPS账号中心根路径、唯一活动入口及点击打开方式核对；新旧入口同时活动仍停止，不猜一个。设置页续跑仍核对原账号/注册及图片完成证据，不重放注册/图片。提供的仅为卡片局部DOM，不据此放宽缺失的页面其他标识，真实结果待用户手动续跑验证；开发不代操作真实页面或写状态。

用户于2026-10-16再次澄清并授权：窗口确认打开后等待15秒即启动下一项，前面任务继续执行，不等待完整任务结束。此要求覆盖此前“不需要并发”被解释成workers=1的串行实现。batch CLI及run_batch默认workers=None：每项提交时才新建独立spawn进程，窗口start成功并退出冷却槽后、连接CDP前通知协调器；协调器从该时刻计时15秒，随后才准备下一项，不受整项worker槽上限阻挡。未打开就失败/已有完成项仅关闭时不额外计时；打开后立刻结束仍保留间隔，单个进程退出不阻塞其他项。账号/环境锁、原断点、防重及跨进程窗口冷却不变；调度通知只传单调时钟，不写状态或配置摘要。显式--workers 1至8仅兼容旧容量模式，可能等待前项完成，当前命令应省略该参数。开发仅离线验证，不代运行或终止已有任务；用户本次只续跑18/19/20，不包含21/22。

批量指定多行使用--rows后跟原始行号列表；与--only-row互斥，按原清单顺序筛选，保持原摘要/状态库/断点及15秒窗口冷却。所有请求行须有效且唯一，否则在创建Store/执行前整次拒绝；不以复制/截取真实清单文件重新编号。多行不能复用单项current-profile-name、bind-row或check-only模式，--status仍可只读筛选。提供测试命令不代表授权代理代执行或恢复其他未选任务。

用户于2026-10-16把1920×1080尺寸设置前移到环境创建/启动阶段，覆盖此前Done后再缩放的要求。profiles创建fingerprint_config.screen_resolution固定1920_1080；启动V1接口的launch_args按JSON数组编码--window-size=1920,1080，保持ip_tab=1/headless=0及原请求保护。指纹分辨率与原生窗口是两项设置，不能只写前者便宣称窗口达标。return_home移除全部CDP尺寸调整，Done完成并消失后直接Back to Facebook Settings→Home；已有原账号中心续跑、防重复Done及严格×定位不变。15秒批量启动冷却、API限速和原数据摘要不变，不更新/重建已有环境指纹，不自动重启已打开窗口；真实AdsPower首次启动效果仍需用户手动验证。

用户于2026-10-16要求批量窗口错峰启动：batch._login固定传stagger_start=True，webmail在实际start_environment调用外进入独立browser_start_slot。按服务别名统一跨进程排队，前次start返回后至少冷却15秒再放下一个，先落盘预留时间、返回/异常后再更新冷却；已执行的网页任务可继续并发，普通独立入口默认行为不变。窗口槽与所有API的1.1秒公共槽分开，冷却等待不持有公共API槽，不阻塞备注读写；并发上限、防重与关闭策略不变。启动冷却失败返回固定browser_start_gate诊断，不重发启动或恢复批量。错峰不能保证消除备注错误，仍需备注回读及具体诊断；开发只用临时记录/假API验证。

用户于2026-10-16明确指定已有账号改名后的当前页面姓名。batch新增--current-profile-name，仅配合--only-row续跑：原清单full_name及批量fingerprint、registration/workflow身份摘要保持首次注册值；当前姓名只在内存作为Workflow.name传给本人主页/设置/2FA/首页核对，不关闭姓名匹配。运行前须已有ready环境及匹配原资料的非prepared注册检查点；缺失、损坏、未提交或原配置不符均停止，不创建环境/注册记录、不重发Submit。registration.prepare的require_submitted默认False以兼容原调用；显式改名续跑使用True且只读原记录。该运行参数从首次配置摘要中排除、不明文持久化，重跑需显式提供；不能把新姓名直接写进原身份摘要或清空防重记录。开发仅离线测试，由用户手动运行。

Next在途时，成功标题可能先于账号节点渲染，或短暂出现同账号的双份节点；这两种状态仅允许限时只读等待，异账号/混合账号仍立即停止。恢复找页仅保留已知账号中心路径的唯一候选，再按原next=attempting检查点等待并完整核对账号、成功说明、旧控件隐藏及Done可用，不重发Next/备注或重绑。超时及核对失败保存totp_stage/totp_success固定诊断，不保存DOM或原始异常。Done完成并消失后直接点击Back to Facebook Settings及Home，尺寸采用上文创建/启动参数，不再在此处调整。

Please re-enter your password标题同时会出现在选完账号后的首次密码确认和Next后的额外确认，不能仅凭标题分类。workflow.center_stage默认将其视为password；只有调用方按本任务已持久化的Next记录显式传入after_next，才分类reauth。_wait_stage与_reconcile_center均从同一WorkflowState取得该上下文；恢复找页只分类候选，不提交。account=attempting、next未开始时沿原有首次password路径确认账号选择结果并单次Continue，不创建optional.totp_reauth；Next已开始仍使用下段额外复核及严格验证码面板关联，不能回退到首次密码来绕过防重状态。首次/额外密码各自的attempting记录结果不明均不可重发。

2026-10-16用户提供Next后再次要求密码的完整页面。完整workflow支持独立optional.totp_reauth检查点，不复用或重置前面的password/skipped步骤。只有next=attempting、备注/填码已完成且只读密钥摘要吻合时，才考虑额外复核；唯一活动弹窗必须吻合已知标题、说明、Password/Continue，原验证码面板须为唯一已知标题、准确本任务姓名/Facebook、六位输入校验中且Next禁用。该旧面板仅作关联证据，排除其内部aria/CSS隐藏副本，不点击它；前景出现其他账号仍停止。Continue前持久化attempting，结果不明或重跑仍停同窗时不重发Continue/Next。只有完整本人2FA成功页才补记done并继续Done；返回验证码页只有当前本人明确拒绝、aria-invalid=true、无校验中且Next启用时，才允许下一次手动续跑生成新码。密码Continue始终不重发，本次提交密码后即便出现明确拒绝也不在同次调用自动重试Next；其余页面仍待核查，不把密码弹窗消失当成功。开发只做离线验证，不恢复批量或代执行真实业务。

用户于2026-10-16要求保持批量停止，仅开发跨进程统一API限速和备注诊断。账号创建本模块所有AdsPower创建、启动、备注查询/更新、active/stop请求通过api_rate_limit，共用同服务1.1秒请求启动间隔和进程锁，含localhost/127.0.0.1/local.adspower.net/::1同端口归一；请求前写入冷却时间，持锁至响应，不自动重发。记录损坏、时钟冲突和90秒排队超时均在发出请求前停止；创建明确未发送可下次重试，其他不明创建保护不变。没有修改shared接口或为邀请/绑卡的调用计数，实际业务仍需用户恢复授权。

profile_remark错误携带固定阶段/原因/HTTP/API数值码，经api_diagnostics白名单验证后由批量v2索引持久化并在终端/--status显示，不记录原始msg、异常文本、备注、凭据或密钥。v1索引只事务新增diagnostic字段，保留所有原环境及防重状态，开发不能迁移真实运行库来验证。remark尝试中或已完成重跑只get_remark按完整预期/密钥摘要核查，不调用save/update；已有同一末段密钥的空白分组或大小写差异也只读保留，不重复追加。当前密钥位于非末段或已有密钥缺最终分隔符则停止核查，不为修格式自动POST；这覆盖早期允许自动补写已有密钥末尾分隔符的实现。首次新密钥仍追加且以|结束，未知POST仍只回读、不重发。

用户于2026-10-16授权新增批量入口account_creation.batch：外部UTF-8文本每行邮箱、密码、英文名、姓、四段SOCKS5代理，整份校验后默认2个独立spawn进程，创建和首次图片分配按清单行号串行准备，网页业务并行。一行一份独立配置，不覆盖PROFILE_CONFIG（只继承分组），不把明文账号/密码/代理/密钥写进批量索引或日志。work/account_creation/batch/tasks.sqlite3保存账号及配置摘要、环境ID、创建/执行/关闭状态和调度token；全局协调锁、账号锁、执行槽锁与原公共环境锁分别保护批量调度、账号任务、同并发设置下的孤儿进程以及实际环境操作。请求前持久化creating、响应后先存ID；超时/缺ID/保存结果不明及creating遗留记录均禁止重发创建，用户核实后--bind-row/--environment-id只回读匹配备注并绑定ID，不启动业务。仅API明确拒绝创建允许下次运行重试。已有环境复用原workflow注册/图片/2FA断点，不重置或绕过单次Submit/Save/Next保护；未知网页仍停该账号，其他账号继续。普通子任务失败保留页面；进程池损坏时剩余项不再创建，待下次续跑。

批量窗口策略已由用户明确为“成功后关闭环境，失败保留”，仅覆盖batch入口的成功场景：完整流程返回本人首页后先持久化业务completed，再持有公共环境锁按确切ID通过active/stop/active关闭并核查。关闭失败只记close_pending，下次只关闭，不重新打开、注册或读取图片。业务失败和不确定状态不关闭；普通webmail及独立入口保持原保留页面行为。失败浏览器可能累积，2个并发表示同时执行数。实际运行依然由用户手动完成，开发测试只用临时库/假API/假业务，不执行55个真实账号；禁止删除批量索引或原续跑/图片记录来重试。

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

完成顺序现为Done→×→首页，窗口尺寸已由上文创建/启动参数设置。×继续使用Back to Facebook Settings的语义入口，排除aria-hidden旧副本，不按SVG路径猜其他Close；入口未就绪时停止，不尝试缩放或换其他Close。Done完成后收尾失败，续跑保留原账号中心候选，即使原2FA弹窗已消失也不新建首页绕过退出步骤；不新增实际运行授权。

离线验证使用 .venv-webhook/Scripts/python.exe，主要测试 tests/test_account_creation*.py 及模块边界。所有网页测试拦截网络请求，只使用本地虚构 HTML；注册测试不能实际 Submit 真实账号。结束时更新本模块进度；本机生产保持暂停。

2026-10-23：名称被平台判为通用地名的明确关联校验错误，按generic_location_name无法创建主页结束；支持提交前已禁用按钮的场景，不伪造点击记录。恢复仍核对原姓名、Brand和个人流程完成；生产停止，真实239未重跑/回填。详见模块进度。

2026-10-23运营更新资料规则：未创建环境的pending及仅source_changed核查任务，执行前采用Google最新有效资料；原业务索引尚未发创建请求时同步摘要，保留任务身份，行号移动同步实际行号。已创建/创建不明环境不重建，继续原环境和断点；AccountStore.begin可选指纹条件防并发派发旧资料。此条覆盖早期资料变化一律停止的描述。
