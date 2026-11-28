# 从立创开发板原图学习绘图与装机表达

画原理图时，从立创开源硬件平台 **立创开发板** 的原生项目选同类模块。先看作者、板名、发布修订和图页。项目预览不可读时，到立创开发板官方文档中心读同板原图。电路接法和额定值另查本板所用料号及原厂指南。记录实际看过哪张图、借鉴哪个表现手法，以及当前工程对应哪一处。板上几何按本工程独立设计。[立创开发板项目目录](https://oshwhub.com/li-chuang-kai-fa-ban) · [实战派 S3 开源项目](https://oshwhub.com/li-chuang-kai-fa-ban/li-chuang-shi-zhan-pai-esp32-s3-kai-fa-ban) · [同板官方原图页](https://wiki.lckfb.com/zh-hans/szpi-esp32s3/open-source-hardware/)

| 打开原图，看什么 | 在新图中怎样落实 | 怎样验收 |
|---|---|---|
| S3 第一张把主控、启动复位、TF、传感和 GPIO 扩展分区。接口旁按真实引脚排列信号，地址说明贴近配置电路。[原图一](https://wiki.lckfb.com/storage/images/zh-hans/szpi-esp32s3/open-source-hardware/index/index_20241021_093556.png) | 在原生图框中先排功能标题、符号、接口方向和跨页出口；组内用局部导线讲清上下拉与配置。网名和物理脚号分别写在各自的位置 | 在输出纸幅找出一组总线的主控脚、外设端、地址和配置电阻。查网表确认跨页连接 |
| S3 第二张把 USB 插座、HUB、转串口和电源画成可独立追读的块。两套降压电路上下对齐，输出分别名为 3V3 和 AU_3V3。[原图二](https://wiki.lckfb.com/storage/images/zh-hans/szpi-esp32s3/open-source-hardware/index/index_20241021_093600.png) | 重复通道同向，反馈、去耦和使能在本块看得全。对独立电源域采用可区分的原生网络名，把本板允许的连接点画出来 | 从两个负载反查各自的供电源和返回，再查网表是否意外并网。从插座追到所选下游口，检查每段真实端点 |
| S3 第三张将麦克风、音频 ADC、编解码器、功放和喇叭接口分区。两路麦克风偏置和局部元件按相同阅读方向展开。[原图三](https://wiki.lckfb.com/storage/images/zh-hans/szpi-esp32s3/open-source-hardware/index/index_20241021_093603.png) | 把成对通道并排，输入、偏置和 RC 网络留在同一区。长距离数字信号可用同名端口，短模拟路径沿导线读得通 | 任选一路从实物接口读到芯片输入。两路有哪些相同元件、哪个设计差异是有意的，都能在图上指出 |

跨页复审时，追第一张主控的 I²C 到第二张的触摸接口和第三张的音频器件，再汇总同一物理总线上的地址、上拉和供电。第三张的 R37 标有 0Ω(NC)，验收类似设计时应按具体装配版本追信号路径，并核对选装信息是否进入 BOM。原图可以说明画法和标注，确认样板实装需要对应的装配资料。[原图一](https://wiki.lckfb.com/storage/images/zh-hans/szpi-esp32s3/open-source-hardware/index/index_20241021_093556.png) · [原图二](https://wiki.lckfb.com/storage/images/zh-hans/szpi-esp32s3/open-source-hardware/index/index_20241021_093600.png) · [原图三](https://wiki.lckfb.com/storage/images/zh-hans/szpi-esp32s3/open-source-hardware/index/index_20241021_093603.png)

小板可在一页内分区，跨域较多时可拆总览、电源、主控、音频和外设等图页。S31 的公开工程给出了后一种组织方式；选参考时还要核发布说明中的硬件修订与验证状态。原生图框填写自己的项目、页名、版本和页码。分隔线、颜色和文字依图页密度及原生样式使用，保持器件、导线、网标与说明文字清晰可辨。[实战派 S31 原生工程](https://oshwhub.com/li-chuang-kai-fa-ban/project_wxwsirbz)

PCB 外观可从 S3 官方正反面实物读出边缘插座、排线接口、背面器件群和丝印之间的关系。对当前板用真实封装及装机方向验证插拔、锁扣、探针、线束和阅读方向；内层回流与配电回到本板叠层、实铜及钻孔验证。[官方正反面实物图](https://wiki.lckfb.com/storage/images/zh-hans/szpi-esp32s3/beginner/introduction/introduction_20241014_211731.png)

## 用参照板考核整机设计

选择本板最像的一条功能链，从操作者动作追到原图、功能块、实际板面和测试方法。实战派 S3 可以用下列三题。换板时替换成该产品最容易失败的使用场景。

- **一根 USB 线能否区分两条数据路径？** 从原图二的插座追到 HUB 的上行，再分别追到 USB 转串口和主控原生 USB。电源通、串口有输出、原生 USB 能枚举，是三个不同的可观察结果。[官方接口说明](https://wiki.lckfb.com/zh-hans/szpi-esp32s3/beginner/introduction.html)
- **上电时谁控制扬声器？** 从第三张功放的 PA_EN 反追第一张 IO 扩展器，再核扩展器供电、复位、端口初态和软件配置顺序。正反面说明图中扩展器标作 TCA9557，原理图 U2 标作 PCA9557PW。遇到这种差异，先查同版 BOM、实装料和相应数据手册，再判默认态及兼容性。[官方原图](https://wiki.lckfb.com/zh-hans/szpi-esp32s3/open-source-hardware/) · [正反面说明图](https://wiki.lckfb.com/storage/images/zh-hans/szpi-esp32s3/beginner/introduction/introduction_20241014_211731.png)
- **屏、摄像头、麦克风和天线能同时在壳内工作吗？** 看连接器朝向及排线占用，按模块资料画天线净空，按声孔对壳体开孔。在本板的装配模型和各层实铜上复查，再分别安排带壳射频与音频测试。[立创整机资料](https://wiki.lckfb.com/zh-hans/szpi-esp32s3/open-source-hardware/) · [乐鑫模组底板布局指南](https://docs.espressif.com/projects/esp-hardware-design-guidelines/en/latest/esp32s3/pcb-layout-design.html#general-principles-of-pcb-layout-for-modules-positioning-a-module-on-a-base-board)

评估“达到参考板的效果”时，分别陈述已看到的图纸组织、板面及装配效果，已量过的本板实铜，以及已实测的功能与性能。参考照片显示不到的内层铜和未验证的样机状态保留为未知。
