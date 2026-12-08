# 大肥鱼本地表情库（本地完成，尚未接入 QQ）

用户已确认：收集机器人加入的所有群中的表情，保存本地；图片文件最多 **5 GB（5,000,000,000 字节）**，达到上限暂停收集，不删除已有文件。此插件不抓历史消息，不主动发群消息。

## 收藏与选用

- 只处理 NapCat 原始群消息中明确标为自定义、热门或商城表情的图片。普通照片、系统小表情、未知图片类型、私聊图片及嵌套转发内容跳过。
- 原文件以内容哈希保存，跨群去重；支持 PNG、JPEG、GIF、WebP，保留原始动画。当前只做格式魔数识别，没有完整图片解码检查。
- 新图先放待选区。管理员在私聊里看图、标注标签，才进入回复用的精选池。程序不会自动把收藏全部当作好图。
- 原有聊天请求中，文字模型可以选一个情绪标签；程序从该标签的精选图里挑选冷却最久的图片。收藏和选图不另开模型请求，提示词会给原有聊天增加少量输入 token。当前文字桥接不具备图片审美或梗意理解能力。
- 标签为：**无语、嘲讽、发癫、开心、安慰、嘴硬**。每条回复最多配一张，同一会话间隔至少 90 秒，同一张图片至少隔 1 小时；冷却记录在配图时写入，不代表消息已经送达。
- 严肃求助、明显难过、学习讲解或用户要求不发图时，规则会抑制配图。这是有限的文字规则，需要真实试聊校准，不能保证理解全部反话。

## 启用后怎样精选

先在 AstrBot 页面把使用者设为管理员，账号在本地页面填写。以下命令只接受 QQ 管理员私聊：

1. `/表情库 状态`：查看占用、精选数量、排队及暂停状态。
2. `/表情待选 1`：看待选区第 1 页，最多 5 张，图片前有序号；换页填 `2`、`3` 等。
3. `/表情精选 2 发癫,嘴硬`：把当前这页第 2 张加入精选，并打上两个标签。多个标签用逗号分隔，不加空格。

序号只对应最近一次预览。插件重载后要重新预览；标签随图片保存在本地索引中。首版没有审美评分、图像自动标注或自动下载网络热梗；这些都没有调用额外模型。

## 加载与数据

目标契约为 AstrBot **4.29.3**、OneBot `aiocqhttp`、NapCat **4.18.38**。插件代码和测试在本机完成，尚未在目标实例导入或验证。

配置默认 `enabled=false`、`reply_enabled=false`。后续先完成 QQ 收发，再在插件管理中加载本包：先只开启收藏，确认真实样本及磁盘路径正确；选好几张图后再开启回复配图。此轮没有改远端配置，也没有重启哥哥电脑的服务。

数据根使用当前实例的 `StarTools.get_data_dir("astrbot_plugin_meme_library")`，下设 `images/` 和 `catalog.sqlite3`。索引仅存图片摘要、格式、大小、精选标签和使用时间，不另存群号、昵称、聊天正文、消息 ID 或下载链接。

**5 GB 是图片文件的上限。** SQLite 索引、临时文件、AstrBot/NapCat 原有缓存和日志另占空间。本插件不会管理或删除 NapCat 的缓存。只认文件签名、不转码；真实运行内存和大库性能尚未测量。单次下载最多 20 MiB，一次下载一个文件，队列最多 16 个 URL，繁忙时跳过，不无限堆积。

到上限后，本次运行暂停新收集；已有精选仍可使用。若管理员手动腾出空间，重载插件可恢复尝试。程序不自动删旧图，也不扩大上限。

只在现有聊天管道生成回复时配图。群收藏使用不唤醒模型的被动过滤器，不扩大聊天白名单；会话关停或单独禁用插件时不收集。会话开关读取失败时跳过采集。

**首版仅支持本地 Agent 的非流式回复。** 开启流式、Live 模式或无法确认回复方式时，不注入选图标记，不提供自动配图。关闭流式后需要做一次真实回复验收。

## 下载边界与离线验证

只下载三个固定腾讯 HTTPS CDN：`gchat.qpic.cn`、`multimedia.nt.qq.com.cn`、`gxh.vip.qq.com`。不使用环境代理、账号 Cookie 或新凭据；拒绝重定向、本机路径和非白名单 URL。资源过期、跳转、超时或过大时跳过，不把签名链接写到日志。某些表情可能因此未能收藏。

离线测试用合成事件、合成图片和模拟网络，覆盖去重、容量并发、重启恢复、下载边界、标签/冷却、被动采集及管理命令。不能据此宣称真实 QQ 能下载、图片能送达或用户觉得表情好笑。

```powershell
& 'C:\Users\David Xu\AppData\Local\Programs\Python\Python312\python.exe' -B -m unittest discover -s staging/astrbot_plugin_meme_library/tests -v
& 'C:\Users\David Xu\AppData\Local\Programs\Python\Python312\python.exe' -B scripts/prepare-meme-library.py
```

`staging/meme-library.prepared.zip` 只含通用插件代码和本说明，不包含已收集表情、密钥、人设或用户背景。独立于含私人资料的 `dafeiyu-local-ready.zip`；此轮两个包都没有外传。

## 固定版本的官方依据

- [NapCat 图片类型枚举](https://github.com/NapNeko/NapCatQQ/blob/v4.18.38/packages/napcat-core/types/msg.ts)：0 普通，1 自定义，2 热门；3 至 7 的含义不同，本版保守跳过。
- [NapCat 消息转换](https://github.com/NapNeko/NapCatQQ/blob/v4.18.38/packages/napcat-onebot/api/msg.ts)：`image.data.sub_type`、商城表情的图片字段及 URL。
- [NapCat CDN 常量](https://github.com/NapNeko/NapCatQQ/blob/v4.18.38/packages/napcat-core/types/constant.ts)、[图片 URL 生成](https://github.com/NapNeko/NapCatQQ/blob/v4.18.38/packages/napcat-core/apis/file.ts)、[mface 定义](https://github.com/NapNeko/NapCatQQ/blob/v4.18.38/packages/napcat-onebot/types/message.ts)。
- [AstrBot 自定义过滤器](https://github.com/AstrBotDevs/AstrBot/blob/v4.29.3/astrbot/core/star/filter/custom_filter.py)、[唤醒处理](https://github.com/AstrBotDevs/AstrBot/blob/v4.29.3/astrbot/core/pipeline/waking_check/stage.py)、[结果装饰](https://github.com/AstrBotDevs/AstrBot/blob/v4.29.3/astrbot/core/pipeline/result_decorate/stage.py)。
- [AstrBot 会话配置接口](https://github.com/AstrBotDevs/AstrBot/blob/v4.29.3/astrbot/core/star/context.py)、[本地 Agent 流式开关和事件覆盖](https://github.com/AstrBotDevs/AstrBot/blob/v4.29.3/astrbot/core/pipeline/process_stage/method/agent_sub_stages/internal.py)。
