## 🚀 Way to AIC | 通往 AI 电商之路
---
### 🌐 官网 Website
- https://waytoaic.com
- https://www.waytoaic.com
---

### 👥 社群招募 Community
`Way to AIC 社群招募 | WaytoAIC.com`

<p align="center">
  <img src="https://github.com/user-attachments/assets/d9f8bbf4-2056-4780-975d-86c885b52bab" width="70%">
</p>

---

### 📣 公众号 WeChat Official Account
`维正 WaytoAIC`

<p align="center">
  <img src="https://github.com/user-attachments/assets/71c71a5c-e68a-4f30-9afb-f2b056619991" width="300">
</p>

---

### 🧠 知识星球 Xiaozhixing
`AI电商之路 WaytoAIC`

<p align="center">
  <img src="https://github.com/user-attachments/assets/9eccef07-0e84-45a7-a415-affcb18c928d" width="200">
  <img src="https://github.com/user-attachments/assets/4e99fbc3-1981-4fee-b113-c9821141102d" width="400">
</p>

---

### 🧩 About Way to AIC

**AIC = AI Commerce**

在 AI 重塑商业的时代，我们希望和每一个拥抱 AI 的卖家：

- 找到场景
- 定义问题
- 积累能力
- 设计系统

共同通往 AI 电商之路。

> Way to AIC 不是教学，不是工具，
> 而是一条所有电商人共同走的进化之路。

### WaytoAIC 理念 | Principles

| 中文 | English |
|---|---|
| 场景先于方法 | Context before method |
| AI 的价值来自真实业务场景，而不是技术本身。 | AI creates value through real business contexts, not through technology alone. |
| 问题先于答案 | Problem before answer |
| 定义问题，比拥有工具更重要。 | Defining the problem matters more than collecting tools. |
| 系统胜过技巧 | System over tricks |
| 技巧是术，系统才是道，决定卖家的上限。 | Tricks are tactical; systems define long-term leverage and ceiling. |
| 共创优于独行 | Co-creation over solo progress |
| 我们相信，真正的进化发生在共同探索的过程中。 | Real evolution happens through shared exploration. |

---

# Amazon Listing Uploader

把写好的 Amazon Listing 批量传到店铺后台。缺的字段自动补,判不准停下问人,写店铺必须人确认。

Upload finished Amazon listings in bulk. Missing fields are filled in, uncertain ones stop for a person, and nothing is written to a store without confirmation.

> 状态 Status:早期版本 Early release。紫鸟通道已在真实店铺跑通;直连 SP-API 只过了模拟测试。

## 快速开始

```bash
git clone https://github.com/WaytoAIC/amazon-listing-uploader.git
cd amazon-listing-uploader
pip install -r requirements.txt

# 不碰真实店铺,先用假通道走一遍
python3 -m listing.cli upload listing/fixtures/sample_upload.csv batches/demo --channel fake
python3 -m listing.cli put batches/demo --yes "确认建品" --channel fake
```

用真实店铺时:

```bash
python3 -m listing.cli detect
python3 -m listing.cli upload listings.csv batches/first --store 你的店铺 --marketplace US --budget 50
# 看 batches/first/待校验.csv 和预览结果,确认后:
python3 -m listing.cli put batches/first --yes "你的确认语"
python3 -m listing.cli readback batches/first
python3 -m listing.cli writeback batches/first
```

店铺配置可选,模板在 `listing/config/stores.example.json`,复制成 `stores.json` 使用。

## 它解决什么

| 能力 | 做法 |
|---|---|
| 通道自动识别 | 紫鸟 SP-API 代理 > 直连 SP-API > 类目模板 xlsx,按手上能力自动选 |
| 店铺校验 | 每条品逐项给出放行、警告、跳过或拦截的原因 |
| 产品类型判定 | 规则库 → 亚马逊标题推荐 + 同类竞品投票,判不准列候选给人选 |
| 缺项自动生成 | 给了就用,没给就生成,全部进 `待校验.csv` |
| 安全写入 | 有新生成项时 `--yes` 不算确认;确认语原样留档;中断后续跑不重复建品 |

## 给了就用,没给就生成

| 字段 | 没给时 | 不会猜的情况 |
|---|---|---|
| 产品类型 | 自动判定 | 判不准时列候选 |
| SKU | 按 `站点-品类码-件数P-尾码` 生成 | 店铺自定义规则对不上时报错 |
| `item_type_keyword` | 取同类竞品最常见值,优先枚举内 | — |
| 品牌 | 店铺只配了一个品牌才用 | 其他情况报错 |
| UPC/EAN | 店铺有 GTIN 豁免才走豁免 | 不生成 |
| 其他必填属性 | 同类竞品最常见值,低置信 | 合规项、保修等卖家申报不抄 |
| 标题、五点、描述 | 不生成,需要自备 | — |

## 产品类型怎么判

1. 规则库命中,不花积分。
2. 亚马逊标题推荐 + 搜 20 条同类竞品投票,每条约 2 次接口调用。
3. 两路一致且竞品过半,高置信放行;竞品 90% 以上一致,中置信放行;两路都指向宽泛类型且竞品 80% 以上,中置信放行。
4. 其余情况停下给人选。人选定后 `listing.cli rules add` 记入规则库。

在 23 个样本上,自动放行 15 条,其中 14 条与基准一致;其余 8 条的候选里都有基准答案。样本少,且基准不等于最优,仅供参考。

竞品只用来参考类型、类目和属性结构,**文案和图片不会进你的 Listing**。

## 已知局限

- 直连 SP-API 未在真实店铺跑过,先用一条可逆的测试品。
- xlsx 是通用列,上传前要对齐后台最新类目模板。
- 报价目前只支持美元和 `DEFAULT`/`AMAZON_NA` 发货,非北美站报价过不了校验。
- 同类竞品靠搜索词筛选,不逐条判断是否同款。官方未承诺搜索排序。
- CSV 里的图片 URL 是否自有无法自动判断,需要你自己保证。

## 给 Agent

Agent 使用说明见 [AGENTS.md](AGENTS.md),包括每种报错怎么补、各通道怎么配。

## English

### Quick start

```bash
git clone https://github.com/WaytoAIC/amazon-listing-uploader.git
cd amazon-listing-uploader
pip install -r requirements.txt
python3 -m listing.cli upload listing/fixtures/sample_upload.csv batches/demo --channel fake
python3 -m listing.cli put batches/demo --yes "confirmed" --channel fake
```

### What it does

- **Channels:** picks Ziniao SP-API proxy, direct SP-API or flat-file xlsx based on what you have.
- **Store checks:** every item gets a pass, warn, skip or block reason.
- **Product type:** rule library first, then Amazon's recommendation plus a vote across 20 similar products. Unclear cases stop for a person.
- **Missing fields:** given values are kept. Missing ones are generated and listed in `待校验.csv` for review.
- **Safe writes:** `--yes` does not count while new generated values are unreviewed. Confirmation text is logged, and resuming never creates a listing twice.

### Never guessed

Brands, UPC/EAN, compliance attributes and seller declarations such as warranty. Competitor text and images are never copied. This tool does not write listing copy.

### Known limits

Direct SP-API has only been tested with mocked HTTP. Flat-file columns must be aligned with the current template. Offers support USD and `DEFAULT`/`AMAZON_NA` only. In 23 samples, 15 passed automatically and 14 of those matched the reference; the sample is small.

Agent instructions are in [AGENTS.md](AGENTS.md).

## License

[MIT](LICENSE.md)
