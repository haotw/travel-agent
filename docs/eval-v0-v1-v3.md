# V0 / V1 / V3 通道对照

| 用例 | 期望 | V0 全走模型 | V1 纯词表 | V3 现状 | V0 耗时 | V3 耗时 |
|---|---|---|---|---|---|---|
| 你好呀 | chat | chat | chat | chat | 2.32s | 0.00s |
| 今天天气不错啊 | chat | chat | chat | chat | 0.94s | 1.34s |
| 你会做什么？ | chat | chat | chat | chat | 0.89s | 1.31s |
| 帮我规划一次杭州3日游，2个大人 | agent | agent | agent | agent | 1.10s | 1.04s |
| 查一下明天杭州的天气 | weather | chat | chat | weather | 0.92s | 0.00s |
| 帮我查上海到杭州的高铁票 | direct | chat | chat | direct | 0.98s | 0.00s |
| 杭州有哪些酒店推荐 | lookup | chat | chat | lookup | 1.02s | 0.00s |
| 帮我查上海到北京的航班 | direct | chat | chat | direct | 1.11s | 0.00s |
| 杭州有什么好吃的推荐 | lookup | chat | chat | lookup | 0.67s | 0.00s |
| 从杭州东站怎么到西湖 | chat | chat | chat | chat | 1.12s | 1.15s |
| 杭州有什么值得去的景点 | lookup | chat | chat | lookup | 0.82s | 0.00s |
| 杭州 | agent | agent | agent | agent | 0.79s | 0.85s |
| 2个大人1个小孩 | agent | agent | agent | agent | 0.87s | 0.92s |
| 预算3000左右 | agent | agent | agent | agent | 8.01s | 1.72s |
| 高铁吧 | agent | agent | agent | agent | 8.01s | 0.98s |
| 特色美食 | agent | agent | agent | agent | 8.01s | 0.89s |
| 可以，就这样 | agent | agent | agent | agent | 1.06s | 1.02s |
| 把第三天换成西湖 | agent | agent | agent | agent | 3.69s | 1.42s |
| 哈哈你真有意思 | chat | chat | chat | chat | 1.57s | 0.89s |
| 谢谢你 | chat | chat | chat | chat | 1.54s | 0.00s |
| 我想去苏州旅行，出发地福州，9月 | agent | agent | agent | agent | 1.88s | 1.68s |
| 明天福州天气怎么样 | weather | chat | chat | weather | 1.04s | 0.00s |
| 去杭州要带伞吗 | weather | chat | chat | weather | 1.61s | 0.00s |
| 厦门这两天热不热 | weather | chat | chat | weather | 1.32s | 0.00s |
| 明天上海天气如何，适合去外滩吗 | weather | chat | chat | weather | 1.78s | 0.00s |
| 后天北京到上海的航班还有余票吗 | direct | chat | chat | direct | 3.92s | 0.00s |
| 明天有去杭州的高铁吗 | direct | chat | chat | direct | 1.18s | 0.00s |
| 北京到上海的机票多少钱 | direct | chat | chat | direct | 1.16s | 0.00s |
| 杭州有什么酒店推荐，干净一点的 | lookup | chat | chat | lookup | 0.94s | 0.00s |
| 成都晚上有什么好吃的 | lookup | chat | chat | lookup | 1.48s | 0.00s |
| 西安有哪些景点值得去 | lookup | chat | chat | lookup | 0.92s | 0.00s |
| 推荐个北京的酒店 | lookup | chat | chat | lookup | 0.88s | 0.00s |
| 杭州酒店 | lookup | chat | chat | lookup | 0.86s | 0.00s |
| 帮我规划杭州三天，顺便看看天气 | agent | agent | agent | agent | 1.23s | 1.06s |
| 明天坐高铁去上海旅游 | agent | agent | agent | agent | 0.90s | 8.01s |
| 查一下高铁票，顺便帮我规划下行程 | agent | agent | agent | agent | 3.12s | 8.01s |
| 嗨，在吗 | chat | chat | chat | chat | 8.01s | 8.00s |
| 谢谢啦 | chat | chat | chat | chat | 8.01s | 0.00s |
| 你好，帮我看看杭州三天怎么玩 | agent | agent | agent | agent | 8.01s | 8.00s |
| 杭洲有什么好玩的 | lookup | agent | agent | lookup | 8.01s | 0.00s |
| 表单提交 | express | agent | chat | express | 1.44s | 0.00s |
| 表单提交 | agent | agent | chat | agent | 1.05s | 0.00s |
| 帮我规划 Shanghai 三天 | agent | agent | agent | agent | 0.90s | 8.01s |
| shanghai 有什么好吃的 | lookup | chat | chat | lookup | 0.94s | 0.00s |
| 苏洲有什么好玩的 | lookup | chat | agent | lookup | 0.84s | 0.00s |
| 上海外滩：万国建筑群，夜景最佳， | agent | agent | agent | agent | 0.91s | 1.49s |
| 高铁吧 | agent | agent | agent | agent | 0.90s | 0.00s |
| 飞机吧 | agent | agent | agent | agent | 0.88s | 0.00s |
| 好的 | agent | agent | agent | agent | 1.14s | 0.00s |
| 谢谢你 | chat | chat | agent | chat | 1.40s | 0.00s |
| 帮我看看这个行程安排合理吗 | agent | agent | agent | agent | 2.55s | 1.29s |
| 那几天天气怎么样 | weather | chat | agent | weather | 0.88s | 0.00s |
| 杭州有什么好吃的 | lookup | chat | agent | lookup | 1.60s | 0.00s |
| 上海 | agent | agent | agent | agent | 0.86s | 0.00s |
| 特色小吃 | agent | agent | agent | agent | 1.17s | 0.00s |
| 人均5000 | agent | agent | agent | agent | 1.93s | 0.00s |
| 都可以 | agent | agent | agent | agent | 3.04s | 0.00s |
| 那就第二个吧 | agent | agent | agent | agent | 1.59s | 0.00s |
| 好的就这样吧 | agent | agent | agent | agent | 1.25s | 0.00s |
| 把第四天改成博物馆 | agent | agent | agent | agent | 8.00s | 0.00s |
| 我想去成都了 | agent | agent | agent | agent | 8.01s | 0.00s |
| 杭州天气怎么样 | weather | agent | agent | weather | 8.01s | 0.00s |
| 推荐个酒店 | lookup | agent | agent | lookup | 8.00s | 0.00s |
| 加进去吧 | agent | agent | agent | agent | 8.01s | 0.00s |
| 杭州 | agent | agent | agent | agent | 1.46s | 1.03s |
| 换成飞机吧 | agent | agent | agent | agent | 1.15s | 0.00s |
| 改成5天 | agent | agent | agent | agent | 3.40s | 0.00s |
| 也想去苏州 | agent | agent | agent | agent | 1.10s | 0.00s |
| 酒店便宜点 | agent | agent | agent | agent | 1.21s | 0.00s |
| queren（确认） | agent | agent | agent | agent | 1.30s | 0.00s |

用例 70 条
- V0 全走模型：命中 44/70，均值 2.52s，最大 8.01s，模型调用 70 次
- V1 纯词表兜底：命中 42/70，均值 0.03ms，模型调用 0 次
- V3 现状：命中 70/70，均值 0.86s，最大 8.01s，模型调用 22 次（跳过 48 条，占 69%）
- V3 相对 V0：均值 2.52s → 0.86s，降 66%
