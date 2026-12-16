# 图片任务接口约定（待后端实现）

> 目标：让图片渲染机和现有三台视频渲染机共用同一套任务中心，但彼此不抢单。
> 核心原则：**不传 type 时行为与现在完全一致**，所以三台视频机一行代码都不用改。

## 0. 为什么必须分开（2026-12-08 实际事故）

图片渲染机接单跑起来后，因为后端 `claim` 和 `stats` 都**完全不认识 type**，
它把视频任务当成图片任务跑掉了 **49 单**（任务号 2839~2900 区间），
每单都回调成 `completed`，`videoUrl` 指向一张 jpg，真正的视频一分未出。

实测证据（可直接复现）：

```
GET /api/video-processing/tasks/stats            -> pending 499 / processing 1203 / completed 1705
GET /api/video-processing/tasks/stats?type=image -> 完全相同
GET /api/video-processing/tasks/stats?type=video -> 完全相同
```

也就是说：`type` 参数被完全忽略，任务表里也没有类型维度。
只要两种任务还混在一个"待处理"池子里，就一定会再抢。

所以本次要的不只是"claim 支持过滤"，而是**从数据到界面都分成两条队列**：

1. 任务表有类型字段
2. claim 按类型过滤
3. stats 按类型分列计数
4. 中台界面分两个列表（视频 / 图片），各自一条待处理、处理中、已完成

---

## 1. 任务类型分派（必须）

现状 `POST /api/video-processing/tasks/claim` 不接收参数，任何调用者都可能领走任意任务。
如果图片机直接调用，会领走视频任务然后跑不了；视频机也会领到图片任务。

需要后端支持 `type` 参数：

```
POST /api/video-processing/tasks/claim?type=image
POST /api/video-processing/tasks/claim?type=video
POST /api/video-processing/tasks/claim          ← 不传：沿用现状（任意类型）
```

| 请求 | 期望行为 |
|---|---|
| 不传 type | **与现在完全一致**，保证三台视频机不受影响 |
| `type=video` | 只返回视频任务 |
| `type=image` | 只返回图片任务 |
| 该类型暂无任务 | 返回 `204`（与现有约定一致，worker 靠 204 判断"暂时没活"） |

如果更习惯用请求体，`{"type":"image"}` 也可以，worker 侧改一个配置字段即可。

---

## 2. claim 返回的任务字段

现有字段保持不变（`id` / `prompt` / `category`），图片任务额外需要：

| 字段 | 必填 | 说明 |
|---|---|---|
| `id` | 是 | 任务 id，全局唯一（用于文件名、对账） |
| `prompt` | 是 | 正向提示词 |
| `category` | 是 | 分类名，**直接作为 NAS 文件夹名** |
| `negative` | 否 | 负面提示词；不传则用工作流内置的默认负面词 |
| `workflow` | 否 | 指定工作流，取值 `横版` / `竖版`；不传时按 category 自动匹配 |
| `seed` | 否 | 不传则每次随机 |

`category` 的约定（重要）：

- 后端写什么，就建什么文件夹，worker 不做改写
- 只做必要的非法字符清洗（`\ / : * ? " < > |` 替换为 `_`）
- **不要写序号前缀**（`01_`、`03-` 这类），否则文件夹名会带序号
- 避免同义词（`风景类` 与 `自然风光` 会被当成两个文件夹）

---

## 3. 完成回调 /complete

现有字段 `videoUrl` 是字符串，且服务端校验必须是 http/https。

一个图片任务可能产出多张（工作流批次数决定），两种方案选一：

**方案 A（改动最小，推荐先上）**
仍传一个 `videoUrl`（第一张图的地址），`remark` 里列出全部文件：

```
videoUrl: https://.../task_1234_1.jpg
remark:   NAS: \\192.168.202.11\...\萌宠类\task_1234_1.jpg | 共 2 张，全部：task_1234_1.jpg, task_1234_2.jpg
```

**方案 B（平台要展示多图时再用）**
新增可选数组字段：

```json
{
  "taskId": "1234",
  "videoUrl": "https://.../task_1234_1.jpg",
  "urls": ["https://.../task_1234_1.jpg", "https://.../task_1234_2.jpg"]
}
```

---

## 4. 上传接口 /upload

现有约定按 mp4 设计（3~30 MB）。图片是 jpg，单张 100~400 KB，需要确认三点：

1. 仍然用 `multipart/form-data` 的 `file` 字段（图片不用改代码，只是文件更小）
2. 不按扩展名/大小拒绝 jpg（现有"不是视频就 400"的校验要放开）
3. 返回的 `data.url` 要求不变：**公网可直接访问、有效期长、支持 Range**

---

## 5. 统计 /tasks/stats

建议加可选 `type` 参数，看板才能分别显示视频和图片的积压：

```
GET /api/video-processing/tasks/stats?type=image
```

不传时返回合并统计（保持兼容）。

---

## 6. 自测命令

```bash
# 不传 type：应与现在输出完全一致
curl -X POST "https://junbo-cy.jetmobo.com/api/video-processing/tasks/claim"

# 只领图片任务
curl -X POST "https://junbo-cy.jetmobo.com/api/video-processing/tasks/claim?type=image"

# 图片任务统计
curl "https://junbo-cy.jetmobo.com/api/video-processing/tasks/stats?type=image"
```

---

## 7. 上线顺序

1. 后端实现 `type` 分派，用上面三条命令自测
2. 确认**不传 type 时返回结果与现在一致**（这一步最关键，保证视频线不受影响）
3. 通知我，图片机开始联调
4. 视频三台不需要任何操作

---

## 8. 中台列表分离（界面侧）

现在中台只有一个列表，视频和图片混排，人看的时候分不清哪单是谁在做、哪种在等。

需要的形态（两种都行，按改造成本选）：

**方案甲：两个页签（推荐）**

```
[ 视频任务 ]  [ 图片任务 ]        ← 顶部页签，默认视频
  待处理 499 | 处理中 12 | 已完成 1705
```

切到"图片任务"只显示 `type=image` 的任务；统计卡片也按当前页签的计数走。

**方案乙：一个列表 + 类型列**

列表加一列「类型」，并支持按类型筛选（下拉或快捷按钮），默认只显示视频。

不管选哪种，`/stats` 要能这样查：

```
GET /tasks/stats              -> 全部（现状不变，向后兼容）
GET /tasks/stats?type=video   -> {"pending":499,"processing":12,"completed":1705}
GET /tasks/stats?type=image   -> {"pending":0,"processing":0,"completed":0}
```

## 9. 存量任务怎么处理

12-08 事故产生的 49 单目前状态是 `completed`，但产物是 jpg，属于**错单**：

| 任务号 | 处理方式 |
|---|---|
| 2839 2841 2843 2844 2846 2847 2848 2849 2850 2851 2852 2853 2854 2857 2858 2859 2861 2862 2863 2864 2865 2866 2867 2868 2869 2872 2873 2874 2875 2877 2878 2879 2880 2881 2882 2883 2885 2887 2888 2889 2890 2891 2893 2894 2895 2896 2897 2898 2900 | 改回 `pending`，并置 `type=video`，让视频机重新跑 |

这批改状态建议直接用 SQL（比在界面上点 49 次可靠）：

```sql
-- 表名/字段名按实际调整；先 SELECT 复核再 UPDATE
UPDATE video_task
SET status = 'pending', video_url = NULL, worker = NULL, claimed_at = NULL
WHERE id IN (2839,2841,...);   -- 完整清单见同目录 12-08-错单清单.txt
```

注意：`processing` 现在有 1203 条，那是更早的孤儿任务，和本次事故无关，先别一起动。

## 10. 验收清单（改完逐条打勾）

- [ ] `POST /claim` 不带参数：行为和现在一模一样（三台视频机不用改、不用重启）
- [ ] `POST /claim?type=video`：只回视频；没有则 `204`
- [ ] `POST /claim?type=image`：只回图片；没有则 `204`（**现在必须回 204**，因为库里没有图片任务）
- [ ] claim 返回体里带 `type` 字段（`"image"` / `"video"`），大小写固定
- [ ] `/stats?type=image` 与 `/stats` 的计数不再相同
- [ ] 中台能看到视频/图片分开的两个列表
- [ ] 拿一条测试图片任务，图片机跑一单，产物落 `1A新一代生图库\<类别>\task_<id>_1.jpg`
