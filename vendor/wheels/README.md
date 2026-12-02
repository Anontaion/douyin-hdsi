# vendor/wheels —— 离线 pip wheel 目录（可选）

`deploy/setup.py` 会优先用这里的 wheel 做离线安装（`pip install --no-index --find-links`）；
目录为空或不存在时自动回退到在线 pip 安装。

仓库本身不提交 `.whl`（体积大、且与 Python 版本/平台绑定）。需要做离线包时执行：

```bash
# Windows x64 + Python 3.12 目标
python deploy/fetch_wheels.py
```

或手动下载：

```bash
pip download -r bridge/requirements.txt --only-binary=:all: \
  --platform win_amd64 --python-version 312 --implementation cp -d vendor/wheels
```
