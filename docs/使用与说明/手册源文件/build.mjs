import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

// 用法：node build.mjs <marked 模块入口路径>。只生成本目录上一级的离线手册。
const root = path.dirname(fileURLToPath(import.meta.url));
const markedModule = process.argv[2];
if (!markedModule) throw new Error('请指定 marked 模块入口路径');
const { marked } = await import(pathToFileURL(path.resolve(markedModule)).href);
const original = fs.readFileSync(path.join(root, '../GeoSpectrum_使用说明.md'), 'utf8');
const manifest = JSON.parse(fs.readFileSync(path.join(root, '../../../app/manifest.generated.json'), 'utf8'));
const { version } = JSON.parse(fs.readFileSync(path.join(root, '../../../app/package.json'), 'utf8'));
const sections = original.split('\n');
function take(title) {
  const index = sections.findIndex(line => /^#+ /.test(line) && line.replace(/^#+ /, '').trim() === title);
  if (index < 0) throw new Error(`缺少原说明章节：${title}`);
  const level = sections[index].match(/^#+/)[0].length;
  let end = index + 1;
  while (end < sections.length && !new RegExp(`^#{1,${level}} `).test(sections[end])) end++;
  return sections.slice(index + 1, end).join('\n').trim()
    .replace(/^#### /gm, '## ').replace(/^### /gm, '## ')
    .replace('“重复质控”', '“重复性质控”');
}

const groups = [
  {id:'start', title:'开始使用'},
  {id:'workspace', title:'工作台'},
  {id:'methods', title:'光谱方法'},
  {id:'analysis', title:'分析测试'},
  {id:'data', title:'数据处理'},
  {id:'tools', title:'工具'},
  {id:'system', title:'系统管理'},
  {id:'help', title:'帮助与故障排查'},
  {id:'reference', title:'文件与术语参考'},
];
const topics = [];
function add(id, group, title, body, options = {}) {
  topics.push({id, group, title, body, ...options});
}

add('welcome','start','手册首页',`
这份手册面向 GeoSpectrum Windows 桌面版，帮助您从启动软件走到采集、分析、质控和报告输出。

## 从这里开始

- **第一次使用**　先看[启动软件](#launch)和[管理员与登录](#login)，再按[首次使用路线](#first-run)设置设备和方法。
- **已经有方法**　按[日常分析流程](#daily)测样、复核和出报告。
- **有文件要接着做**　从[工作文件与旧文件速查](#formats)查打开入口。换电脑前先看[数据库和备份](#files)。
- **看到估计值或异常提示**　先核对[谱图和含量](#spectra)，再检查[标准曲线](#curves)和[数据检查](#quality)。

## 如何浏览

左侧目录支持逐级展开、收起，点击主题后在右侧阅读。正文中的蓝色文字可以跳到相关说明。页面底部提供“上一页 / 下一页”，上方提供阅读历史的“后退 / 前进”。

每篇说明尽量按“从哪里进入 → 如何操作 → 完成后检查”的顺序编排。搜索覆盖标题和正文；按 **/** 可将焦点移到搜索框。字号按钮调整阅读大小，“打印本页”可打印或另存为 PDF。

## 适用范围

适用于当前 GeoSpectrum Windows 内部测试版。各主题说明软件操作。真实转角、汞灯光谱与整机联动仍需现场验证。

本手册是独立的离线 HTML 文件，双击后在浏览器中阅读；不需要登录软件、启动服务或联网。它借鉴旧 DIRECT.CHM 的层级目录与主题跳转形式，内容按当前软件重新组织。
`, {lead:'按任务学习，按菜单查阅。', related:['first-run','daily','navigation','files']});

add('launch','start','启动软件与正常退出',take('一、启动前须知')+'\n\n## 启动步骤\n\n'+take('1. 启动软件')+'\n\n## 正常退出\n\n'+take('14.2 正常退出'), {lead:'只双击主程序，配套后端由软件管理。',related:['login','faq-start','files']});
add('login','start','管理员与登录','## 第一次登录桌面版\n\n'+take('2. 第一次登录桌面版')+'\n\n## 使用已有账户\n\n'+take('3. 已经初始化过的电脑')+'\n\n## 登录后检查\n\n确认工作台可以打开，顶部显示当前账户。需要切换账户时，使用顶部“退出登录”按钮；采集运行中应先完成安全停止。', {related:['users','navigation','faq-password']});
add('first-run','start','首次使用路线',`
首次使用可分为四个阶段。下面每一项都可以点击打开详细步骤。

## 1. 建立本机环境

1. [启动软件并登录](#login)。
2. [设置主题、分析参数和备份目录](#settings)。
3. [检查本地服务与数据库](#overview)。
4. 有旧数据时，执行[旧方法与配置迁移](#migrate-methods)；没有旧数据可直接新建方法。

## 2. 准备方法与样品

1. 在[软件设置](#devices)核对设备参数，需要时用模拟设备练习。
2. 需要时建立[色散校准](#dispersion)。
3. [新建方法](#method-create)，设置[方法参数](#conditions)、[分析谱线](#lines)与[标准点名称](#standard-names)。
4. [预览、保存并使用方法](#method-publish)。
5. 在[样品队列](#queue)中核对样号和重复次数，临时摄谱可以采后补录。

## 3. 采集、分析与质控

1. [创建样品摄谱任务](#capture-create)，按装样顺序[完成各次重复](#capture-run)。
2. [查看谱图](#spectra)，检查样号、峰位和重复数据。
3. [定量分析与慢进](#analysis)。
4. [重复性质控](#quality) → [标准曲线](#curves) → [合并样品结果](#results)。

## 4. 输出与保留记录

1. [建立、预览并确认报告](#reports)。
2. [选择输出格式并保存](#exports)。
3. [创建在线备份并校验](#backup)。
4. 正常关闭主窗口。

**完成标志：**报告来源可追溯到方法版本、采集数据与曲线快照，输出文件可打开，备份校验通过。单独完成“分析运行”还不等于已经得到可输出的最终报告。
`,{related:['daily','standard-names','faq-report']});
add('daily','start','日常分析流程',take('四、日常分析的最短操作顺序')+'\n\n## 开始前核对\n\n- 核对当前方法名称与版本。\n- 标准样与未知样的类型、名称和重复次数正确。\n- 本轮使用的数据、曲线和报告来源对应同一套方法口径。\n\n## 流程跳转\n\n[样品队列](#queue) → [创建采集](#capture-create) → [执行采集](#capture-run) → [分析](#analysis) → [质控](#quality) → [曲线](#curves) → [合并结果](#results) → [报告](#reports) → [备份](#backup)。',{related:['first-run','capture-run','reports']});

add('navigation','workspace','认识界面与菜单',`
## 界面分区

- **左侧导航：**工作台、光谱方法、分析测试、数据处理、工具、系统管理、帮助。
- **顶部：**当前方法、切换明暗主题、专注模式及账户入口。可按 Ctrl+Shift+F 切换专注模式。
- **中央工作区：**所选功能的列表、参数、曲线或结果。
- **运行消息：**记录操作结果、告警与错误，排查问题时优先保留原始提示。

## 使用层级菜单

侧栏可展开或收合为图标。选择对应分组可打开子菜单。选择子项进入对应页面或内部视图，按 Esc 或点击外部区域收起。长菜单可滚动，键盘方向键可辅助切换焦点。

## 为什么入口不同

**入口不显示：**当前账户没有所需权限。**入口显示但不可用：**通常尚未选择当前方法，或页面内还缺少必要输入。先查看禁用原因，不要反复点击。

点顶栏的方法名称进入方法页，点名称右侧的箭头切换方法。编辑草稿时可直接进入“分析谱线”或“预览与打印”。新建样品摄谱、蒸发摄谱或导入预备摄谱文件前，先打开可用的方法。已有的分析、重算和报告记录可进入相应页面后选择。
`,{entry:'左侧导航与顶部工具栏',related:['faq-menu','method-publish','users']});
add('overview','workspace','工作台概览',take('第 1 步：检查工作台和本地服务')+`

## 当前版本的显示提示

检查工作台的本地服务状态、[关于软件](#about)和实际任务消息。服务通道提示需要结合当前模式判断，浏览器开发和桌面运行的本机能力不同；发现异常时记录错误码及当前任务，不沿用历史截图的状态文字判断。

## 完成后检查

本地服务已连接、当前方法符合本次任务，近期消息没有未处理错误。服务离线时先按[服务连接排查](#faq-service)处理。
`,{entry:'工作台 → 工作台概览',related:['messages','about','faq-service']});
add('messages','workspace','阅读与保存运行消息',`
## 查看消息

登录后底部“信息记录”默认收起，保留连接状态、最新消息和未读告警提示。点箭头展开，可在“常规信息”和“通信命令”中按文字筛选。选“详细”查看任务号、时间和错误码等信息。

点“暂停”只冻结消息列表，采集和分析仍在进行。点“继续”恢复刷新。要中止真实摄谱，在相应摄谱窗口点“停止摄谱”，核对停机回执。

## 保存证据

需要导出运行消息时使用界面提供的导出入口，在桌面“另存为”对话框中选择位置。保存后核对实际文件名；取消对话框不会产生文件。

## 出错后怎么做

先确认任务是否已安全停止，再根据提示修正输入、恢复任务或重新建立任务。不要只截取“失败”二字，也不要反复提交同一个无效输入。报告问题时可使用[故障信息清单](#faq-evidence)。
`,{entry:'工作台 → 工作台概览；各任务的运行消息区域',related:['capture-run','faq-evidence','exports']});

add('method-create','methods','新建与另存方法',take('6.1 新建方法')+`

## 下一步

依次核对[方法参数](#conditions)和[分析谱线](#lines)。[预览、保存并使用方法](#method-publish)中也说明了怎样导出单个方法、备份方法库和恢复 .mtd 文件。
`,{entry:'光谱方法 → 方法管理与参数',related:['conditions','lines','method-publish']});
add('method-publish','methods','预览、保存并使用方法',take('6.4 预览、保存并使用方法'),{entry:'光谱方法 → 方法管理与参数',related:['method-create','preview','faq-menu']});

add('print-settings','methods','页面与打印机设置',`
## 操作步骤

1. 选中已保存的方法，进入“光谱方法 → 预览与打印”。
2. 在“打印设置”选择打印机，等纸张列表载入后选纸张、方向、版式和字号。展开“高级打印设置”可调整边距。
3. 点“更新预览”，按[参数预览与打印](#preview)核对页数、表格和单位。下次还要沿用这些设置时，点“保存默认值”。

## 无法打印时

确认选择了驱动支持的纸张，再点“检查连接”。此操作只测试连接。已提交的任务请在“最近打印任务”和 Windows 打印队列中查看。
`,{entry:'光谱方法 → 预览与打印 → 打印设置',related:['preview','exports']});
add('conditions','methods','设置方法参数',take('6.2 配置方法条件')+`

## 数值输入与保存

输入框可暂时清空，保存前请补齐数值。若提示方法已有更新，请先记下本次修改，再刷新核对最新版本。原有采集和分析结果保留当时的方法版本。
`,{entry:'光谱方法 → 方法管理与参数',related:['lines','method-publish','interval']});
add('lines','methods','配置分析谱线',take('6.3 配置分析谱线和标准点')+`

## 当前条件不可检测时

先核对理论波长和实际波长，再检查所属转角的 CCD 与色散标定。若同一波长可落在多个转角，请回到“方法管理与参数”明确谱线归属。引用的内标线或定位线已停用时，请重新选择可用的谱线。
`,{entry:'光谱方法 → 分析谱线',related:['standard-names','conditions','profiles']});
add('standard-names','methods','标准点与标准样名称对应',`
## 核心规则

使用本批标准样建立曲线时，样号须与方法中的**标准点名称**对应。例如标准点叫 S1、S2、S3、S4，录入样号时也使用这些名称。同一标准样的连续重复应录在同一组，按实际次数填写重复数。

未知样品使用独立名称，例如 QA-1。不要把未知样品命名为某个标准点，也不要仅靠队列顺序代替名称匹配。

## 操作检查

1. 在分析谱线中保存标准点名称和已知标准值。
2. 建立队列或采集任务时核对样号和重复次数。
3. 完成采集、分析及重复性质控。
4. 在“标准列表”核对参与拟合的标准点和强度。若要用本批已测标样校正已有曲线，在“数据预览”勾选标样、核对标准值，点“一键校正”。
5. 检查拟合结果和试样分析值，点“下一谱线”确认当前线。

示例名称只用于说明对应规则，不提供通用标准浓度。实际标准值应来自您采用的标准样资料。
`,{entry:'光谱方法 → 分析谱线；分析测试 → 样品分析 → 标准曲线',related:['queue','capture-create','curves','faq-curves']});
add('preview','methods','参数预览与打印',`
## 操作步骤

1. 先保存要输出的方法，再进入“光谱方法 → 预览与打印”。
2. 核对方法名称和版本。如需调整版式，参见[页面与打印机设置](#print-settings)。
3. 点“更新预览”，检查方法条件、谱线、内标关系、标准点和分页。
4. 点“导出 PDF”或“导出 TXT”保存方法参数，或点“打印”提交到 Windows 打印队列。

## 用于测量

预览和打印不会切换当前方法。要改用这个方法，请回到“方法管理与参数”点“使用方法”，再核对顶栏名称。
`,{entry:'光谱方法 → 预览与打印',related:['method-publish','print-settings','exports']});

add('queue','analysis','样号与样品队列',take('第 7 步：建立样品队列'),{section:'准备与采集',entry:'分析测试 → 样号与样品队列',related:['standard-names','capture-create','formats']});
add('dispersion','analysis','色散摄谱与校准',take('第 5 步：需要时建立色散校准'),{section:'准备与采集',entry:'分析测试 → 色散摄谱',related:['devices','conditions','mercury']});
add('capture-create','analysis','创建样品摄谱任务',take('8.1 建立样品摄谱')+'\n\n## 曝光条件的设置位置\n\n'+take('曝光条件的设置位置'),{section:'准备与采集',entry:'分析测试 → 样品摄谱',related:['capture-run','queue','standard-names']});
add('evaporation','analysis','蒸发摄谱实验',take('8.3 蒸发摄谱实验'),{section:'准备与采集',entry:'分析测试 → 蒸发摄谱',related:['capture-create','dispersion','interval']});
add('capture-run','analysis','执行、续测与停止采集',take('8.2 执行任务'),{section:'准备与采集',entry:'分析测试 → 样品摄谱',related:['spectra','analysis','messages']});
add('hardware','analysis','摄谱中的转角执行',take('8.4 摄谱中的转角执行'),{section:'准备与采集',entry:'分析测试 → 色散摄谱／蒸发摄谱／样品摄谱',related:['devices','capture-run','hardware-limit']});

add('spectra','analysis','谱图查看、叠加与定位',take('第 9 步：查看采集谱图'),{section:'查看与分析',entry:'分析测试 → 谱图查看',related:['capture-run','analysis','exports','interval']});
add('analysis','analysis','定量分析与逐谱线慢进',take('第 10 步：执行定量分析和慢进复核'),{section:'查看与分析',entry:'分析测试 → 样品分析',related:['profiles','quality','faq-analysis']});
add('quality','analysis','重复性质控',take('11.1 重复质控'),{section:'质控、曲线与结果',entry:'分析测试 → 样品分析 → 显示结果 → 数据检查',related:['analysis','curves','results']});
add('curves','analysis','拟合并发布标准曲线',take('11.2 标准点和曲线'),{section:'质控、曲线与结果',entry:'分析测试 → 样品分析 → 显示结果',related:['standard-names','quality','results','faq-curves']});
add('results','analysis','合并并保存样品结果',take('11.3 合并样品结果'),{section:'质控、曲线与结果',entry:'样品分析 → 右键单击谱图 → 分析操作 → 合并记录',related:['curves','reports','faq-report']});

add('interval','data','全时数据与预备摄谱转换',`
## 导出全时数据

${take('12.3 导出全时数据')}

## 导入预备摄谱文件

${take('12.4 导入预备摄谱文件')}
`,{entry:'数据处理 → 打印与导出 → 全时数据',related:['spectra','recalculate','formats']});
add('recalculate','data','重新计算与强度输出',`
## 重新计算含量

${take('12.1 重新计算含量')}

## 输出强度表

${take('12.2 输出强度表')}
`,{entry:'数据处理 → 重新计算',related:['profiles','curves','migrate-results','exports']});

add('reports','data','建立、确认与输出分析报告',take('第 13 步：建立、预览、确认和导出报告'),{entry:'数据处理 → 打印与导出 → 分析报告',related:['results','exports','faq-report']});
add('exports','data','文件保存、导出与打印',`
桌面版导出报告、强度表、全时数据时，在保存窗口选择文件名和位置。样品、强度和合并结果的工作文件由软件自动保存，位置可在“工具 → 软件设置”中查看。

## 选择格式

| 需要做什么 | 常用格式与入口 |
|---|---|
| 提交分析结果 | 分析报告 → PDF 或 Excel |
| 查看各次测量的峰值和背景 | 强度数据 → PDF 或 Excel |
| 查看逐帧谱线强度 | 全时数据 → 导出 Excel |
| 保留强度文本 | 样品分析 → 分析计算 → 打印到文本 |
| 保存方法参数或谱图 | 方法 PDF、谱图 CSV 或 PDF |
| 交换样品队列 | 样品队列 SAM |
| 保存故障上下文 | 运行消息 LOG |

## 输出前后检查

1. 确认方法版本、样品、元素、CCD 和所选范围。
2. 在报告预览中核对样号、元素、含量和单位，再确认导出或打印。
3. 保存后打开文件，检查内容和文件名。取消另存不会删除已经建立的报告版本。

纸质输出请选择可用的 Windows 打印机。提示已提交打印后，检查打印队列和实际出纸情况。
`,{entry:'各页面的保存、导出或打印入口',related:['reports','print-settings','spectra','queue']});

add('devices','tools','设备调试与实时观察',take('第 4 步：连接模拟设备并做实时诊断'),{entry:'工具 → 软件设置、调试对中',related:['dispersion','capture-create','hardware-limit']});
add('mercury','tools','调试对中切换转角',take('在调试对中切换转角'),{entry:'工具 → 调试对中',related:['dispersion','devices','hardware-limit']});

add('migrate-methods','tools','旧方法与配置迁移',take('3.1 迁移旧方法和配置')+'\n\n## 数据保护\n\n原始 MTD、CFG、OPT 保持只读。先检查暂存报告再提交，读取器失败时保存诊断，不通过修改历史原件解决。迁移后检查方法草稿与已发布状态，再选择适合的当前方法。',{section:'旧版数据迁移',entry:'工具 → 旧数据迁移 → 方法与配置',related:['method-publish','formats','migrate-spectra']});
add('migrate-spectra','tools','旧谱数据迁移',`
## 支持的文件

本入口处理 CDT、CMT、EDT、WDT 旧谱数据。DAT/PDT 结果文件使用[旧结果迁移](#migrate-results)，SAM 使用[样品队列](#queue)导入。

## 操作步骤

1. 选择旧谱文件，执行暂存与校验。
2. 检查格式、CCD 布局、记录数、数据块、坏帧和源文件指纹。
3. 报告无阻断问题后原子提交。
4. 到[谱图查看](#spectra)核对样品和曲线；全时数据需要时进入[全时区间处理](#interval)。

解析在临时副本中进行，原件不回写。遇到未知格式、截断或损坏数据，应保留原件和报告，不更改扩展名来尝试导入。
`,{section:'旧版数据迁移',entry:'工具 → 旧数据迁移 → 谱图数据',related:['formats','spectra','interval']});
add('migrate-results','tools','旧结果迁移',`
## 操作步骤

1. 在旧结果迁移页选择 DAT 或 PDT 文件。
2. 执行只读暂存和校验。
3. 检查样品、谱线、矩阵维度、方法匹配状态和源文件指纹。
4. 无阻断问题后原子提交，核对迁移后的记录。

## 方法匹配与后续使用

旧版 DAT 可用于[分析报告](#reports)。旧版 PDT 在[重新计算](#recalculate)中按来源和曝光区间匹配方法。若有多项候选，请核对实际方法版本。缺少可用曲线快照时，可用方法里保存的标准点强度拟合。

只读迁移不会覆盖旧 DAT/PDT，也不会把重新计算的结果写回旧格式。
`,{section:'旧版数据迁移',entry:'工具 → 旧数据迁移 → 分析结果',related:['formats','recalculate','migrate-methods']});

add('settings','tools','软件设置、数据保存位置和备份目录',take('第 2 步：设置主题、分析参数和备份目录'),{entry:'工具 → 软件设置',related:['files','backup','devices']});

add('users','system','用户与权限',`
## 账户和角色

系统内置系统管理员、方法管理员、分析员、只读用户等角色。管理员主要负责本机设置与身份管理，方法管理员负责方法配置，分析员执行分析流程，只读用户可查阅和导出已有结果与谱图。角色名称不等于拥有全部业务操作权限，以页面实际列出的权限为准。

## 新建账户

1. 使用具备用户管理权限的账户进入本页。
2. 点“创建用户”，填写用户名和至少 8 位的初始密码，从四个内置角色中选择一个。默认选中“分析员”。
3. 点击创建按钮，刷新后核对账户列表、角色和启用状态。
4. 新账户登录后检查所需入口是否可见。

## 重置个人账户密码

系统管理员在账户列表找到要处理的用户名，点击该行“重置密码”。输入两次相同的新密码（8 至 200 个字符），点“确认重置”。无需输入原密码，也无法查看原密码。

该账户的旧会话和自动登录会失效。重置本人密码后会返回登录页，其他账户可继续使用。重置不会启用已停用的账户，也不会修改角色或业务记录。内置管理员的密码固定。

## 启用与停用

在账户列表中对其他账户使用启用/停用按钮。当前界面不提供停用自身账户的操作。停用影响后续访问，不删除其历史操作记录。

## 查看角色权限

在“角色与权限”中点“查看权限明细”，可查看各角色能执行的操作。已有账号使用的历史角色仍然有效，仅供查看，创建用户时无法选择。系统管理员忘记密码时，请参阅[忘记密码怎么办](#faq-password)。修改已有账号的角色请联系维护人员。
`,{entry:'系统管理 → 用户与权限',related:['login','faq-menu','faq-password']});
add('backup','system','备份数据库与校验',take('14.1 创建并校验备份')+`

如需恢复，请保留现库和已验证的备份文件，联系维护人员处理。
`,{entry:'系统管理 → 备份与维护',related:['maintenance','files','faq-password']});
add('maintenance','system','数据库整理与日志清理',`
## 数据库整理

先创建并校验数据库备份。需要回收删除数据后留下的空闲空间时，点“整理数据库”。整理不会删除现有业务结果。

## 清理记录文件

点“清理记录文件”可清理超过 30 天的历史日志。当前日志和样品工作文件保留。
`,{entry:'系统管理 → 备份与维护',related:['backup','files']});

add('builtin-help','help','软件内的离线帮助',`
## 使用方式

登录后进入“帮助 → 离线帮助”。在“主题目录”上方输入主题名、按钮名、文件后缀或完整错误码。点搜索框右侧的 × 恢复目录。点配图可放大，按 Esc 关闭。

## 常用搜索词

- 查为什么没有含量，搜索“估计值”“内标无效”或“信号饱和”。
- 查为什么文件打不开，搜索“文件说明”或错误码，如 SAMPLE_WORK_FILE_MISMATCH。
- 查怎样继续一次测量，搜索“续测”“同条件重测”或“校线结果”。

本手册可单独在浏览器打开，支持全文搜索、章节跳转和打印，不需要登录软件。
`,{entry:'帮助 → 离线帮助',related:['faq-evidence','navigation','about']});
add('about','help','关于软件',`
## 查看内容

在“帮助 → 关于软件”查看名称、版本、版权和更新状态。具备权限时可核对安装标识、导入激活或续期文件。经授权开启“模块远程诊断”后，可点“刷新共享快照”更新自检信息和脱敏日志。处理完点“结束诊断共享”，反馈截图请遮住临时访问令牌。

## 出现问题时记录

记录软件版本、发生时间和具体提示，结合[运行消息](#messages)说明操作；管理员可补充模块检测结果。不要向无关人员发送密码、会话信息或完整业务数据库。

如果账户看不到此入口，先确认权限；不要将页面不可见等同于服务离线。
`,{entry:'帮助 → 关于软件',related:['overview','files','faq-evidence']});
for (const [id,title,source,related] of [
  ['faq-start','双击后没有窗口','1. 双击后没有窗口',['launch','faq-service']],
  ['faq-service','本地服务离线','2. 显示本地服务离线',['overview','about']],
  ['faq-menu','菜单灰色或找不到入口','3. 菜单灰色或不能进入',['method-publish','users']],
  ['faq-curves','标准曲线无法拟合或确认','4. 标准曲线无法拟合或确认',['standard-names','quality','curves']],
  ['faq-report','报告为空或不能输出','5. 报告列表为空或不能输出',['results','reports','exports']],
  ['faq-password','忘记密码怎么办','6. 忘记管理员密码',['users','backup']],
]) add(id,'help',title,take(source),{section:'常见问题',related});
topics.find(t=>t.id==='faq-service').body += '\n\n## 重新启动后检查\n\n等待本地服务连接后查看工作台的最新消息和实际操作状态。若仍无法连接，保留版本、时间和错误提示后联系维护人员，不通过删除数据库重试。';
add('faq-analysis','help','分析没有完成或表单报错',`
1. **无法打开谱图**　核对样号、方法版本和记录数。每批最多 200 条。新版工作文件须与原数据库匹配，旧版 CDT、CMT 逐个打开。
2. **F9 无法测量**　核对是否漏填样号。在同一条记录上按 F5、F6 校线。仍有偏移时，核对峰位并再次按 F6。右键单击谱图，选“分析操作 → 校线结果”，检查待确认的峰位。
3. **测量已暂停**　核对当前谱线后按空格或点“继续测量”。若提示需要慢进人工干预权限，请由有权限的人员复核。
4. **不能确认下一谱线**　检查“数据检查”中的待处理组、内标状态和标准点。若显示“待拟合”，点“重新拟合”并核对结果。

问题仍存在时，请记录软件版本、分析批次、样号、谱线和完整提示。
`,{section:'常见问题',related:['analysis','quality','faq-evidence']});
add('hardware-limit','help','真实设备与模拟器的区别',take('7. 真实转角或汞灯功能')+'\n\n## 模拟器可以验证什么\n\n可用于熟悉界面、验证状态推进、样品数据处理和错误反馈。模拟帧与随机种子可支持重复验证，但不会证明真实串口连接、光学条件、仪器保护或测量性能已通过现场验收。',{section:'常见问题',related:['devices','hardware','mercury']});
add('faq-evidence','help','如何记录和反馈故障',`
## 建议保留的信息

1. 软件版本、构建标识和发生时间。
2. 从哪个菜单进入、点击了什么、期望结果与实际结果。
3. 方法及版本、任务或报告编号；必要时记下样品与 CCD。
4. 完整错误码、原始错误内容及相关运行消息。
5. 是否使用模拟器，是否只在某个输入或某个账户下发生。

## 先做的检查

确认任务已安全停止；保存消息和必要截图；检查输入及目录权限。不要先删除数据库、修改历史原件或反复覆盖输出文件。

对外提供资料前去除密码和无关业务数据；优先提供最小可复现步骤与诊断信息。
`,{section:'常见问题',related:['messages','about','backup']});

add('files','reference','程序、数据库与备份在哪里',`
| 内容 | 默认位置或说明 |
|---|---|
| 直接启动的主程序 | 项目主文件夹中的 GeoSpectrum.exe |
| 配套后端 | 与主程序同目录的 geospectrum-backend.exe，由主程序启动 |
| 默认数据目录 | %LOCALAPPDATA%\\cn.geospectrum.desktop |
| 数据库和工作文件 | 以“工具 → 软件设置 → 数据保存位置”为准。自动保存的文件在“样品工作文件”子文件夹 |
| 导出的方法、报告和表格 | 保存时选择的文件夹 |
| 数据库备份 | “系统管理 → 备份与维护”中的备份目录 |

## 定位或更换数据目录

点“打开样品文件夹”查看当前的[工作文件](#formats)。更换数据目录时，选择独立的本机空文件夹并保存，正常退出后再启动。软件会复制并校验数据库和工作文件。详细步骤见[软件设置](#settings)。数据库备份、导出的方法和工作文件请分别妥善保管。

## 升级或复制程序

主程序和后端必须来自同一次构建，并成对放置。移动程序不会自动搬迁用户数据库。便携演示版通过自己的启动脚本使用 demo-data，不能把演示数据库误认为正常账户的业务库。
`,{related:['launch','backup','settings']});
add('formats','reference','工作文件与旧文件速查',take('工作文件与旧文件速查'),{related:['files','migrate-methods','migrate-spectra','migrate-results','exports']});
add('profiles','reference','计算档案与常用术语',`
## 计算档案

- **新版定量（支持峰面积）：**高斯模式保存峰高、中心、Sigma 和面积，并以面积参与定量。
- **旧版兼容：**用于复现旧版相关计算行为。

它们不是可以随意互换的显示选项。重算时明确选择，报告应保留所用档案，比较结果时同时核对档案和方法版本。

## 常用术语

| 术语 | 使用时的含义 |
|---|---|
| 草稿 / 发布版本 | 可编辑准备状态 / 后续数据引用的不可变版本 |
| 当前方法 | 当前运行选用的方法；不一定等于正在浏览的列表项 |
| CCD / 点位 / 波长 | 检测阵列、采样位置与经校准对应的波长坐标 |
| 燃烧帧 / 暗帧 | 采集阶段的原始帧类型，查看与处理时需区分 |
| 平均谱 / 全时区间 | 平均结果 / 保留逐帧过程的数据 |
| 标准点 / 标准样 | 方法中已知数值点 / 与之名称对应的实际采集样品 |
| RSD | 相对标准偏差，结合方法阈值和有效重复次数检查 |
| 快照 | 某次质控、曲线、合并或报告结果的固定记录 |
| SHA-256 | 文件或数据内容指纹，用于核对来源与完整性 |
| 恢复演练 | 在隔离副本中验证备份，不等于切换当前数据库 |
`,{related:['analysis','standard-names','backup','method-publish']});
add('protection','reference','数据保护与使用边界',take('六、文件和数据保护原则')+'\n\n## 本手册的使用边界\n\n手册中的模拟操作不代替真实设备说明、现场安全操作规程或正式发布验收。遇到界面与文档不同，先核对版本并保留提示；不要为了照着文档执行而绕过产品校验。',{related:['hardware-limit','backup','faq-evidence']});

const ids = new Set(topics.map(t => t.id));
if (ids.size !== topics.length) throw new Error('主题 ID 重复');
for (const topic of topics) {
  for (const id of topic.related || []) if (!ids.has(id)) throw new Error(`无效关联 ${id}`);
  for (const match of topic.body.matchAll(/\]\(#([^)]+)\)/g)) if (!ids.has(match[1])) throw new Error(`无效跳转 ${match[1]}`);
  // 中文标点紧接文字时，显式处理加粗，避免 Markdown 分隔符直接显示在正文中。
  topic.html = marked.parse(topic.body.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>'));
  delete topic.body;
}
const entryToTopic = {
  '工作台概览':'overview','关于软件':'about','用户与权限':'users',
  '方法管理与参数':'method-create','分析谱线':'lines','预览与打印':'preview',
  '旧数据迁移':'migrate-methods','样号与样品队列':'queue','谱图查看':'spectra',
  '调试对中':'mercury','软件设置':'settings','色散摄谱':'dispersion','色散曲线':'dispersion',
  '蒸发摄谱':'evaporation','蒸发曲线':'evaporation','样品摄谱':'capture-create','样品分析':'analysis',
  '重新计算':'recalculate','打印与导出':'reports','导入预备摄谱文件':'interval',
  '备份与维护':'backup','离线帮助':'builtin-help',
};

const entries=manifest.modules.flatMap(m=>m.navigation_entries||[]);
for(const entry of entries) if(!ids.has(entryToTopic[entry.label])) throw new Error(`未覆盖菜单：${entry.label}`);
const data = JSON.stringify({groups,topics}).replace(/</g,'\\u003c');
const template = fs.readFileSync(path.join(root,'template.html'),'utf8');
const destination = path.join(root,'../GeoSpectrum_使用手册.html');
fs.writeFileSync(destination,template.replaceAll('__APP_VERSION__', version).replace('/*__MANUAL_DATA__*/',data),'utf8');
console.log(JSON.stringify({file:destination,groups:groups.length,topics:topics.length,menuEntries:entries.length,bytes:fs.statSync(destination).size}));
