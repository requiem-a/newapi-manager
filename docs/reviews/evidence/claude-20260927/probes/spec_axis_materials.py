"""Materialize the spec/evidence review as machine-readable JSON (not a report markdown)."""
import json
from pathlib import Path

ROOT = Path('C:/Users/ytz/AppData/Local/Temp/deepseek-python-review-20260924-7e39')
OUT = ROOT / 'probes/evidence'

def ref(rel, lines, tree='final'):
    return {'path': str(ROOT / tree / rel), 'lines': lines}

def report(stage, lines):
    return ref(f'docs/reports/PY-{stage:02}-2026-09-24/report.md', lines)

def spec(lines):
    return ref('docs/acceptance/python-refactor.md', lines, 'original-spec')

findings = [
    {
        'id': 'S01', 'severity': '验收阻塞', 'confidence': '高',
        'title': '已确证的跨账号明文缓存泄漏被错误归为 M2 非阻塞遗留',
        'requirement': '原始规格允许一般缓存身份历史不足留给 M2，但明确例外：确证跨账号泄漏须显式正确性修复。',
        'facts': 'PY04 证据已记录删除 alice、bob 占据同 ref 且同 token id 后，bob 收到 alice 明文、零上游请求；报告却称只记录即通过。PY08 与路线图沿用这一豁免。',
        'classification': '旧缺陷，非本批引入；但属于本批明确验收条件，旧缺陷不自动豁免。',
        'evidence': [spec([147,147]), ref('docs/deepseek-handoff.md',[63,65],'original-spec'), report(4,[148,148]), report(4,[186,191]), ref('docs/reports/PY-04-2026-09-24/cmd-09-cache-identity-probe.txt',[1,25]), report(8,[108,113])],
        'limits': '此轴未重新运行产品泄漏探针；报告附原始结果和冻结实现证实其自认事实。不得把该缺陷描述为重构新增。'
    },
    {
        'id': 'S02', 'severity': '验收阻塞', 'confidence': '高',
        'title': '运行期经入口查找业务依赖与状态仍存在，却被认定无反向依赖/薄入口完成',
        'requirement': '服务依赖应显式传递，不通过入口全局变量互相寻找；入口不得持有运行状态；下层不得有等价动态反向调用。',
        'facts': '入口把 sys.modules[__name__] 传给 checkin/query/monitor/usage 等域；域保存 _owner，getattr(_mod(), name) 再调用入口业务名。入口仍定义三套签到状态、monitor_state 与出口锁。PY08 探针主动将 upstream._owner 标注为“模块引用，允许”，其检查的是无直接 import，不是无运行期反向依赖。纯 AST 盘点得到 205 处 _name/_call/_owner_attr 常量名读取/调用（不含全部间接依赖）。',
        'classification': '结构验收未完成；对象 is 同一性只能排除副本分裂，不能证明依赖方向正确。',
        'evidence': [ref('docs/development-plan.md',[81,83],'original-spec'), ref('docs/development-plan.md',[114,118],'original-spec'), spec([190,195]), ref('backend/checkin.py',[67,108]), ref('backend/query.py',[70,96]), ref('backend/upstream.py',[71,100]), ref('balance_server.py',[315,363]), ref('balance_server.py',[1696,1732]), ref('docs/reports/PY-08-2026-09-24/py08_ownership_probe.py',[290,310]), report(8,[72,74]), report(8,[99,101])],
        'limits': '不以入口1852行、checkin1974行本身定罪；问题是已可定位的状态归属和动态反向查找。'
    },
    {
        'id': 'S03', 'severity': '验收证据不充分', 'confidence': '高',
        'title': 'PY03-E / PY05-H 把普通结束或软停止当成规定的取消/在途线程场景',
        'requirement': 'PY03-E 包含准备阶段已切节点后的 error/cancel、在途同步请求；PY05-H 要求实际 fast HTTP 与 slow 后台在成功部分账号后取消。',
        'facts': 'PY03“未完成同步请求”测试只 await asyncio.sleep(0)，既没有线程也没有 task.cancel；另取消用例发生在 asyncio.Event 等待且不覆盖准备阶段。PY05 两个名为取消的测试只置 running=False；HTTP fast 正常跑完，slow start/stop 使用软停止，未在 fast HTTP 请求中 task.cancel。PY08 生命周期复验只对通用站点取消，不补这些指定路径。',
        'classification': '证据覆盖对象与场景不符；实际产品失败/是否基线已有由主审双版本探针判定。',
        'evidence': [spec([123,131]), spec([155,164]), ref('tests/test_py03_upstream_resources.py',[562,632]), report(3,[90,90]), ref('tests/test_py05_checkin_orchestration.py',[888,952]), ref('tests/test_py05_checkin_orchestration.py',[955,1001]), ref('tests/test_py05_checkin_orchestration.py',[1004,1083]), report(5,[79,83]), report(8,[105,105])],
        'limits': '未重复主审的 fast/slow task.cancel、准备 error/cancel、provider 同步在途和资源超时复现。'
    },
    {
        'id': 'S04', 'severity': '前置补证不足', 'confidence': '高',
        'title': 'PY00 最终补证路径判定恒为空，不能证明新增模块隔离面完整',
        'requirement': 'PY00-A/D 要求导入前隔离、副作用守卫及所有真实持有方路径清点。',
        'facts': 'py08_py00a_probe 枚举仅入口的 Path 且先筛到 data/repo 两根内；inside=false 被定义成 static/other，随后检测 not inside and kind==data 不可能成立。用原脚本抽取代码和虚构 Path 重现：USAGE_FILE 错指源码根仍 outside=[]；两个根外路径完全不入清单。结论 ok 也未检查 cfg_data_dir_is_temp 或虚构认证布尔值。',
        'supplementary_facts': 'conftest 导入期 setdefault 对已存在的空 AUTH_PASSWORD 无效，PROJECT_ROOT 重定向及网络守卫仍是 autouse fixture，晚于收集期；抽取原 AST 的空值见证未导入产品、未写 .env。报告敌意环境命令为 env -u，不能覆盖空字符串场景。',
        'classification': '验证脚本存在确定假阴性；不能据此反推冻结产品的实际数据路径一定错误。',
        'evidence': [spec([74,80]), ref('docs/reports/PY-08-2026-09-24/py08_py00a_probe.py',[114,147]), ref('docs/reports/PY-08-2026-09-24/py08_py00a_probe.py',[218,228]), ref('tests/conftest.py',[28,36]), ref('tests/conftest.py',[134,155]), ref('tests/conftest.py',[201,226]), report(8,[77,90])],
        'witness': str(OUT / 'spec-axis-predicate-witnesses.json'),
        'limits': '未运行全量、未实际生成 .env；仅检验原证据谓词与导入期环境处理。'
    },
    {
        'id': 'S05', 'severity': '验收证据不充分', 'confidence': '高',
        'title': 'PY08-C 的回退读取与 PY08-E 的读回同一性被过度陈述',
        'requirement': '最终数据前后读取/回退和独立进程磁盘读回必须可追溯并保持身份、日期、基线和已确认状态。',
        'facts': 'PY08 report:103 称回退后用真实 app 读取；脚本494-515实际上删除临时工作数据、复制golden、直接read_json，没有重新启动app或旧版本读取。生命周期脚本346的state_matches_memory比较对象是空dict，日志192实际为null；其最终门槛383-387允许所有账号均pending且只要求存在含a1的用量键，未比较身份、日期、quota/used0或内存同值。',
        'attachments': '冻结报告目录缺 snapshot-c-head.json、snapshot-c-final.json、py08e-report.json。cmd13只存final输出，无HEAD比较输出；cmd14因脚本[:4000]截断，缺cycle/checks完整内容。Temp/py08下列到三文件仍存在（只列名称/大小/mtime，未读取数据）。',
        'classification': '可重跑/可补附件，不代表产品已丢数据；但当前发布的“全部独立证据齐备”不成立。',
        'evidence': [spec([201,210]), report(8,[102,105]), ref('docs/reports/PY-08-2026-09-24/py08_data_probe.py',[489,515]), ref('docs/reports/PY-08-2026-09-24/py08_lifecycle_probe.py',[342,346]), ref('docs/reports/PY-08-2026-09-24/py08_lifecycle_probe.py',[382,395]), ref('docs/reports/PY-08-2026-09-24/cmd-14-py08-lifecycle.txt',[192,202]), ref('docs/reports/PY-08-2026-09-24/cmd-13-py08-data.txt',[1452,1459]), report(8,[208,213])],
        'witness': str(OUT / 'spec-axis-predicate-witnesses.json')
    },
    {
        'id': 'S06', 'severity': '原规格与报告豁免冲突', 'confidence': '高（规范冲突）',
        'title': 'PY06-D 将批次取消已完成查询的记账缺口定义为非缺口',
        'requirement': 'PY06-D要求异常/取消/退出最后成功项仍保存；原完成门槛亦要求查询/签到取消后的已确认结果不丢。',
        'facts': 'PY06 report:81/143将整批await未返回前的所有查询结果一律定义为“没有任何已确认条目”，用无用量文件作为通过条件。原规格没有这项豁免；测试在整体查询上打桩并验证取消传播/锁释放，不含部分账号成功后再取消及读盘的要求。',
        'classification': '报告重新解释验收条件，不宜标全通过；是否产品旧缺陷或回归需主审独立确认。',
        'evidence': [spec([172,177]), ref('docs/development-plan.md',[119,121],'original-spec'), report(6,[79,83]), report(6,[109,110]), report(6,[142,145])],
        'limits': '本轴不据此断言新增回归，亦未重复运行产品场景。'
    },
    {
        'id': 'S07', 'severity': '执行安全与复现材料需说明', 'confidence': '高（文本/代码事实）',
        'title': '离线与未触碰主服务的总括性声明必须保留事故限定',
        'facts': 'PY01 report:26/155自述探针意外调用真实uvicorn.run并尝试8003，绑定因既有进程占用失败；PY07 report:148自述证据脚本导入前未设虚构认证，写入并删除工作树.env。PY08 ownership脚本main在进入真实TestClient lifespan前没有内置网络守卫或上游替身（188/245），日志确有启动补快照。无外部runner日志时不能证明该脚本全程被守卫。',
        'classification': '安全执行记录，不是产品缺陷；已承认的端口尝试/写入不能被最终回归全绿抹去。',
        'evidence': [ref('docs/deepseek-handoff.md',[69,75],'original-spec'), report(1,[24,26]), report(1,[149,155]), report(7,[148,148]), ref('docs/reports/PY-08-2026-09-24/py08_ownership_probe.py',[180,198]), ref('docs/reports/PY-08-2026-09-24/py08_ownership_probe.py',[242,257]), ref('docs/reports/PY-08-2026-09-24/cmd-12-py08-ownership.txt',[1,8])],
        'limits': '未检查8003、未读取原.env。不能仅凭脚本缺守卫声称实际外网请求成功、真实数据被读或主服务受影响。'
    },
    {
        'id': 'S08', 'severity': '次要证据错误/阶段回退缺口', 'confidence': '高',
        'title': '路由计数与阶段回退说明存在可定位错误',
        'facts': 'PY02报告85将60误称52显式+PY03新增；其脚本遍历全部app.routes并按method计数，实际是52显式+框架GET/HEAD八条，非新增业务。PY03承认重跑覆盖PY00 route-reconcile.json；不能把该附件视作未变基线原件。PY05回退建议把整个入口还原HEAD，会同时丢PY01—04成果；不满足按阶段回退保留前置的交付约束。',
        'evidence': [report(2,[85,85]), ref('docs/reports/PY-02-2026-09-24/route-reconcile-py02.py',[24,31]), ref('docs/reports/PY-02-2026-09-24/route-reconcile-py02.py',[57,66]), report(3,[155,155]), report(5,[120,120]), ref('docs/deepseek-handoff.md',[108,110],'original-spec')],
        'limits': '最终52集合对账未受这一计数错误否定；仅指出阶段证据与回退说明不能逐字照用。'
    }
]

matrix = [
    {'stage':'PY-00','requirements':'A导入前隔离；B六项基线与退出码；C52完整路由；D持有方隔离清点','spec':spec([68,81]),'implementation':['tests/conftest.py','tests/test_py00_isolation.py'],'tests_evidence':[report(0,[64,88]), report(8,[77,90])],'delivered_verdict':'部分通过→称PY08最终补齐','review_verdict':'B/C有有限可核查日志和清单；A/D补证不能支持全通过（S04）；事故过程见S07。','gaps':['S04','S07']},
    {'stage':'PY-01','requirements':'A/B最终app鉴权；C配置时序优先级/cwd；D/E创建生命周期与两app隔离','spec':spec([83,99]),'implementation':['backend/app.py','backend/api/auth.py','backend/config.py'],'tests_evidence':['tests/test_py01_app_factory.py', report(1,[91,95]), ref('docs/reports/PY-01-2026-09-24/versions.txt',[23,28])],'delivered_verdict':'通过','review_verdict':'鉴权/工厂/配置修复有具体HTTP和探针证据；不独立重跑。前置部分通过未经补证先推进和8003尝试为执行记录问题；完整架构到PY07仍未收敛。','gaps':['S02','S07']},
    {'stage':'PY-02','requirements':'A四类账号往返；B整份覆盖读改写保留其他配置；C路径/同名跨站；D错误；E下标ref','spec':spec([101,117]),'implementation':['backend/repositories/accounts.py','backend/repositories/sites.py','backend/repositories/settings.py','backend/repositories/ref.py','backend/services/accounts.py'],'tests_evidence':['tests/test_py02_repositories.py', report(2,[104,108])],'delivered_verdict':'通过','review_verdict':'有具体往返/非法输入/ref行为断言；本轴未发现对应产品反证；阶段60路由说法错误，且当时未搬handler由PY07完成。','gaps':['S08']},
    {'stage':'PY-03','requirements':'A凭据/代理隔离；B复用与代数；C同一所有者；D会话TTL/429/非JSON；E准备/在途/取消释放','spec':spec([119,133]),'implementation':['backend/upstream.py','backend/infra/http.py','backend/infra/pool.py','backend/query.py','backend/services/keys.py'],'tests_evidence':['tests/test_py03_upstream_resources.py', report(3,[86,90])],'delivered_verdict':'通过','review_verdict':'A-D有具体替身和对象测试；E缺同步在途及准备阶段取消证据，hook归属变化未消除运行时入口回调。','gaps':['S02','S03']},
    {'stage':'PY-04','requirements':'A三HTTP四类账号；B分页/额度；C缓存；D明文回退；E精确失效；确证跨账号泄漏须修','spec':spec([135,147]),'implementation':['backend/services/keys.py','backend/repositories/locations.py'],'tests_evidence':['tests/test_keys.py','tests/test_py04_keys_service.py',report(4,[140,148]),ref('docs/reports/PY-04-2026-09-24/cmd-09-cache-identity-probe.txt',[1,25])],'delivered_verdict':'通过（泄漏留M2）','review_verdict':'不能接受阶段通过；已复现泄漏恰落入原规范必须修复的例外，不是可豁免普通历史策略。','gaps':['S01']},
    {'stage':'PY-05','requirements':'A三类结果/任务；Bmanual；C一次token；D并发成功保留；E身份跨日；F取消落盘；G续期配置；Hfast/slow实际取消','spec':spec([149,164]),'implementation':['backend/checkin.py','backend/services/checkin_state.py'],'tests_evidence':['tests/test_py05_checkin_orchestration.py',report(5,[73,85])],'delivered_verdict':'通过','review_verdict':'A-G多项有行为/磁盘证据；F站点cancel不能代H；H实际为软停或正常结束，无法据此通过规定task.cancel场景。状态仍持有于入口。','gaps':['S02','S03']},
    {'stage':'PY-06','requirements':'A五查询/健康；B used0/归属；C91天裁剪；D100条批量+异常取消保存；E监控/SMTP；F启动快照调度','spec':spec([166,179]),'implementation':['backend/query.py','backend/monitor.py','backend/usage_schedule.py','backend/services/usage.py','backend/services/health.py'],'tests_evidence':['tests/test_py06_query_monitor_usage.py',report(6,[99,117])],'delivered_verdict':'通过','review_verdict':'A-C/E及批量写次数有具体证据，SMTP取消不撤回规则明确；D取消保存被重释为无文件通过，F登记替身不是完整调度集成。','gaps':['S06']},
    {'stage':'PY-07','requirements':'A52分发；B静态边界；C两入口；D生命周期重启；E在线线程Session回收；F薄入口/依赖；G代理诊断脱敏','spec':spec([181,195]),'implementation':['backend/app.py','backend/static_site.py','backend/system.py','backend/upstream.py','backend/infra/http.py','backend/infra/pool.py'],'tests_evidence':['tests/test_py07_routes_static.py','tests/test_py07_lifecycle_resources.py','tests/test_py07_thin_entry_system.py',report(7,[116,125])],'delivered_verdict':'通过','review_verdict':'A-C/G有具体HTTP/子进程证据；F与原架构约束直接冲突；E超时仍关闭在途session为报告已明言事实，产品影响由主审专项复現。','gaps':['S02','S07']},
    {'stage':'PY-08','requirements':'A最终路由/契约；B归属/依赖/薄入口；C同数据/回退；D全量；E生命周期并发/读盘；F变更/文档','spec':spec([197,210]),'implementation':['本阶段仅tests三个文件lint清理及报告/探针，后续编排文档回写'],'tests_evidence':[report(8,[47,68]),report(8,[94,106]),ref('docs/reports/PY-08-2026-09-24/hashes.txt',[1,110])],'delivered_verdict':'全部通过，Go硬前置满足','review_verdict':'不接受全通过。A保存的63响应在明确替身/动态豁免下相等；D日志与最终哈希绑定有效（不重复全量）；F旧测试未削弱可确认；B直接不符，C/E声明超出附件/断言能力，PY00/PY04/PY05等缺口未闭合。','gaps':['S01','S02','S03','S04','S05','S06']}
]

materials = {
    'review_scope': '独立 spec/证据轴；原始规范优先；不修产品，不跑全量，不调用上游，不读真实.env/数据。',
    'overall': '交付包含实质拆分、原测试保持和大量离线证据；但不能按原始规格认定PY00—PY08全部完成或Go前置满足。',
    'verification_facts': {
        'snapshot_files':338,'tracked':136,'untracked':202,'snapshot_hash_mismatches':0,
        'original_spec_files':11,'identical':9,'changed':['CONTEXT.md','docs/development-roadmap-go-sqlite.md'],
        'spec_change_interpretation':'未改原始验收细则；主要改为已完成/前置已满足，并在路线图将泄漏等列非阻塞，是结论与例外解释问题而非偷偷修改测试门槛正文。',
        'py08_complete_hash_mentions_verified':153,'py08_hash_mismatches':0,
        'baseline_test_files':27,'unchanged_baseline_test_files':26,'changed_baseline_test':'tests/conftest.py +54/-0','new_test_files':10,'pytest_config_unchanged':True,
        'frontend_files_normalized_compared':73,'frontend_changes':0,
        'earlier_hash_differences':'PY00—06哈希是中间版本。不能因与最终不同就称伪造。PY07绑定的完整列表（含证据）与最终相符；PY08覆盖最终入口/backend/tests/前端/探针。',
        'temporary_final_copy':'Temp/py08/final存在；仅metadata对比73个入口/backend/tests文件大小均与冻结清单一致；未读取该临时副本源码正文或数据，因此不宣称字节级哈希一致。',
        'missing_published_attachments':['docs/reports/PY-08-2026-09-24/snapshot-c-head.json','docs/reports/PY-08-2026-09-24/snapshot-c-final.json','docs/reports/PY-08-2026-09-24/py08e-report.json'],
        'temporary_attachment_listing':'上述三个basename在Temp/py08仍存在（名称/大小/mtime已记录）；未读内容。'
    },
    'document_provenance': {
        'existing_plans':'AGENTS、handoff、development-plan、acceptance、ADR规范在original-spec中已有且逐字相同，不能将git未跟踪等同本批创建/实现。Go/SQLite/Playwright均仍为规划，未因报告文档而算实现。',
        'post_py08_updates':'ORCHESTRATION:77-98明确PY08报告后编排方只回写CONTEXT、路线图、README、REFACTOR_NOTES；因此PY08 report:31的“README等非本批且未触碰”只适用于PY08执行者当时，不描述冻结整批最终状态。',
        'refs':[ref('docs/reports/ORCHESTRATION.md',[77,98]),report(8,[24,31]),ref('CONTEXT.md',[11,15])],
        'commits':'HEAD=baseline=29226ab6d5c825f36fcccb580891850797a4fb3a；全部源码/报告未提交。没有独立阶段commit或完整阶段快照，阶段回退不能凭哈希自动恢复。'
    },
    'findings':findings,'stage_matrix':matrix,
    'supporting_files':[str(OUT/x) for x in ('spec-axis-static-audit.json','baseline-tests.diff','spec-axis-predicate-witnesses.json','py08-temp-listing.json','py08-final-source-metadata.json')],
    'not_claimed':['没有声称实际外网/SMTP请求成功或主服务受损','没有声称哈希不同的中间报告伪造','没有把旧缺陷当重构新回归','没有以缺附件断言产品必坏','未重复主审全量与取消/资源超时场景']
}
(OUT/'spec-axis-review.json').write_text(json.dumps(materials,ensure_ascii=False,indent=2),encoding='utf-8')
print('wrote', OUT/'spec-axis-review.json')
print('findings:',len(findings),'stage rows:',len(matrix))
