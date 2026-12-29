"""证据结构：把"看到了什么"和"这意味着什么"分开存。

对应文档第 3 周交付物里的「证据结构」。

★ 这个文件里唯一需要你多想的一件事：stance（立场）和 claim（被检验的说法）
  为什么放在 Evidence 上，而不放在 ToolResult 上。

  因为同一条原始数据，对不同的说法立场相反。
  日志里那句 "Connection refused"：
    - 对「根因是 Redis 不可达」  -> 支持
    - 对「根因是数据库慢查询」  -> 反驳（连接是被拒绝的，不是等超时的）
  原始内容一个字没变，立场却相反。

  所以立场不是数据的属性，是"数据 + 说法"这一对关系的属性。
  把它塞进工具返回值，等于让数据源替模型下结论 ——
  模型只需要照抄工具的态度，报告里的根因就再也追不回依据了。

  副作用：同一条日志如果检验了两个说法，就是两条 Evidence。
  这不是重复，这正是"一条证据能同时支持一个、反驳另一个"的诚实表达。
"""

from dataclasses import dataclass
from enum import Enum


class Stance(str, Enum):
    """一条证据相对于某个说法的立场。

    只有两个值，刻意不给 NEUTRAL：
    觉得"中性"通常只是还没想清楚这条证据和结论有什么关系。
    真无关就不该进证据表 —— 它进的是原始日志，留着但不算证据。
    """

    SUPPORTS = "supports"    # 这条数据让这个说法更可能成立
    REFUTES = "refutes"      # 这条数据让这个说法更不可能成立


@dataclass(frozen=True)
class Claim:
    """一句可被判真伪的说法，带编号。

    为什么要把一句话单独建对象、还给它编号？
    因为证据和结论之间原来靠**文本相等**关联：
        ev.claim == finding.claim
    模型下一轮写「根因是 Redis 连不上」，只差三个字，关联就断了 ——
    报告会被判"这个说法没被检验过"，拒得莫名其妙，模型也不知道怎么改。

    Java 里你早懂这件事：**外键用 ID，别用姓名**，有人改个名 join 就断了。
    说法的文字只是给人看的标签，关系本身要挂在编号上。
    """

    claim_id: str
    text: str


@dataclass(frozen=True)
class Evidence:
    """一条证据 = 一个观察 + 它针对的说法 + 立场。

    frozen=True：建好之后不许改。证据是被结论引用的，
    如果报告出完之后还能回头改 observation，那"依据"就失去意义了。
    Java 里等价于 final 字段 + 没有 setter。
    """

    evidence_id: str
    """稳定编号，报告里的每条结论都要引用它。

    有了它，"根因是 Redis"这句话才变得可检查：
    你能顺着编号回去问"你凭什么这么说"，而不是只能重跑一遍调查。
    """

    source: str
    """哪个工具给的，如 query_logs / query_metrics。出问题时能定位到数据源。"""

    observation: str
    """只写看到了什么，不带任何判断。

    ✅ "10:08 出现 Unable to connect to redis://10.0.0.5:6379: Connection refused"
    ❌ "10:08 Redis 挂了导致报错" —— 这是结论，不是观察，它该出现在报告里而不是这里
    """

    claim_id: str
    """这条证据在检验哪个 Claim。

    注意措辞变了：以前这个字段是说法的原文，现在是它的编号。
    同一句 observation 指向不同 claim_id，就是不同的 Evidence。
    """

    stance: Stance
    """相对于上面那句 claim，这条证据是支持还是反驳。"""

    query: str = ""
    """查询条件（如服务、指标、时间窗口），用于解释这条证据是怎么查出来的。"""

    time_range: str = ""
    """证据覆盖的时间范围。"""

    raw_ref: str = ""
    """原始数据引用（如 execution_id 或日志来源），便于回溯原文。"""
