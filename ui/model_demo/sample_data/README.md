# 课程试玩数据

网页试玩用六座真实城市搭建了一个小型旅行场景。餐厅、住宿、景点、航班、价格和距离均为本项目编写的虚构记录。每次提交需求都会调用仓库中的检索、Z3 求解与参考验证模块。正式实验使用完整 TravelPlanner 沙箱，历史回放展示归档实验的输出。

从仓库根目录运行以下命令即可生成数据库。只需 Python 3.11+ 标准库。

```sh
python ui/model_demo/sample_data/build_demo_db.py --out .travel-demo-data/travelplanner.sqlite
```

生成器同时写入并核对 `sample-data.json`。其中 `kind` 为 `course_sample`，`routes` 列出三条线路。启动示例工作台时将 `TRIPTRACE_DATA_DIR` 指向该目录。正式全库沿用项目默认路径 `data/travelplanner.sqlite`。

| 演示路线 | 有航班的日期（含首尾） | 推荐人数与预算 |
| --- | --- | --- |
| Washington ↔ Myrtle Beach | 2022-03-13 至 03-15 | 1 人，1,400 美元 |
| Santa Ana ↔ Houston | 2022-03-21 至 03-23 | 2 人，3,000 美元 |
| Asheville ↔ Minneapolis | 2022-03-07 至 03-09 | 3 人，2,300 美元 |

每座城市有 16 家餐厅、4 处住宿和 5 个景点。同一对城市提供双向地面交通，每个表列日期、每个方向另有两个航班。地面距离按城市对存储，和正式数据库一样不分日期。数据库共 81,920 字节，通过仓库的 SQLite 表定义和索引生成。城市范围与行数可以在 [manifest.json](manifest.json) 中核对。

在同一对话中依次提交以下四句话，即可看到预算更新、酒店锁定、早餐去重替换，以及检索模块补查低价候选的过程。

1. 我想从华盛顿去默特尔比奇，2022年3月13日到3月15日，1人，预算1400美元。
2. 预算减少25%，保留酒店。
3. 换掉第2天的早餐。
4. 把预算改为300美元。

## 上游数据来源

OSU 的数据卡将 CC BY 4.0 标在 train、validation、test 三份查询文件上。项目仓库使用 MIT 软件许可，并通过另外的下载链接提供规划沙箱。论文附录说明了 Google Places、Kaggle 等数据来源。试玩生成器只生成本项目自编记录。完整沙箱的本地获取与构建方式见仓库根目录 README。[官方数据卡](https://huggingface.co/datasets/osunlp/TravelPlanner/blob/main/README.md) · [官方仓库与数据库下载说明](https://github.com/OSU-NLP-Group/TravelPlanner#setup-environment) · [TravelPlanner 论文](https://proceedings.mlr.press/v235/xie24j.html)
