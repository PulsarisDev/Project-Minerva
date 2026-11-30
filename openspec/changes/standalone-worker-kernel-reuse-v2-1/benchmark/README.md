# v2.1 固定旧版基准计划

本目录固定 v2.1 性能对照的旧版输入和环境。旧版源码提交为 `c472d11cb4b7801d637ebbb6433cb6b591f92c94`，独立 checkout 是该提交的 `git archive`，不修改现有工作区或正在运行的 Minerva 容器。完整基线数据、分阶段观测、预先固定的门槛和新版本对照属于 tasks 1.2、1.3、8.5；这些结果尚未写入，不能从本计划推断性能提升。

## 固定环境

| 项目 | 值 |
| --- | --- |
| 源码提交 | `c472d11cb4b7801d637ebbb6433cb6b591f92c94` |
| 旧版基础镜像 | 本机 `wolframresearch/wolframengine:15.0`，`sha256:a35f363ffc12cb707e530b7a361ec4b56721ee0a1de8b294a5283b32c5fa679d`，amd64 |
| 无网络构建时使用的已缓存父镜像 | `minerva-wolfram-pool`，`sha256:8c040145c15bc0c35dfa51011f5837bc4d4177bb2788abec7471b6863769b62b`，amd64；构建时用 pinned `server.py` 覆盖镜像内代码 |
| 本次已构建隔离镜像 | `minerva-v21-baseline:c472d11`，`sha256:2fb6f696e3dfc47c1fad4d5b27b2a3f70a8f7c2a62aab08da24cbbb03409c40c`，amd64 |
| 主机 / 容器平台 | Apple Silicon 主机，Docker linux/amd64 仿真；新旧比较必须使用同一主机与镜像架构 |
| 旧运行时 | 单容器内 `n` 个 Wolfram kernel 子进程，旧程序每次求值后销毁实例 |
| 服务资源限制 | 每个隔离服务固定 2 CPU、4 GiB 内存、128 PID；许可证只读挂载 |
| 标准复数 | 每个场景至少 30 次；另有 1000 次连续复用序列，由 task 8.4 验收 |

镜像 ID 是本机观测值；其他机器重建会有不同镜像 ID，需记录真实 ID。完整 Engine `$Version` 与 `$SystemID` 仍须按 task 1.4 从实际 kernel 探测，不能把镜像标签当成完整引擎版本。

## 固定输入与采样

`fixtures.json` 包含三个完整、无数据库 Session 的旧版 TaskRequest：小型代数化简、三阶多项式求导与二阶级数。以文件原始 SHA-256 标识输入集，比较前不得修改。旧版按文件顺序循环，分别在 n=1 和 n=2 下测量；预热后至少 30 次，每次记录总耗时与成败。另行记录服务启动至首个 ready、kernel PID、ready / replenishing、内存和可取得的内部阶段时间。旧接口不提供的阶段须记 null 和说明，不得估算为零。新版本使用等价数学输入和相同核查规则，记录转换后的请求哈希。

队列负载单独使用并发度 `n+1` 和 `2*n+1`，记录等待次序、状态码、排队与执行时长；输入仍来自同一 fixture 集。并发负载与顺序稳态分别统计，不混合计算 p50/p95。每组先记录旧版，再在看见新版结果之前固定验收门槛。

## 可重跑命令

从仓库根目录执行，使用独立目录与标签。命令里的 `WOLFRAM_LICENSE_DIR` 应指向本机现有许可证目录；脚本不读取或输出许可证内容。

```bash
mkdir -p /private/tmp/minerva-v21-baseline-c472d11
git archive c472d11cb4b7801d637ebbb6433cb6b591f92c94 | tar -x -C /private/tmp/minerva-v21-baseline-c472d11
cat > /private/tmp/minerva-v21-baseline-c472d11/deploy/wolfram-pool/Dockerfile.local-baseline <<'DOCKERFILE'
FROM minerva-wolfram-pool
USER root
COPY server.py /opt/minerva/server.py
USER 999:999
EXPOSE 8088
ENTRYPOINT ["python3", "/opt/minerva/server.py"]
DOCKERFILE
DOCKER_BUILDKIT=0 docker build --pull=false -f /private/tmp/minerva-v21-baseline-c472d11/deploy/wolfram-pool/Dockerfile.local-baseline -t minerva-v21-baseline:c472d11 /private/tmp/minerva-v21-baseline-c472d11/deploy/wolfram-pool
```

使用固定镜像单独运行旧版服务时，先检查许可证并发许可与当前服务占用；不要停止或替换已有容器。为避免端口冲突，旧版独立容器映射到 8099（n=1）或 8100（n=2），镜像内仍监听 8088。本次已分别启动、采样并停止这两个隔离容器；现有部署未被修改。

```bash
docker run --rm --name minerva-v21-baseline --platform linux/amd64 --user 999:999 --cpus 2 --memory 4g --pids-limit 128 --security-opt no-new-privileges:true -e WOLFRAM_POOL_SIZE=1 -v "${WOLFRAM_LICENSE_DIR}:/home/wolframengine/.WolframEngine/Licensing:ro" -p 127.0.0.1:8099:8088 minerva-v21-baseline:c472d11
PYTHONPATH=/private/tmp/minerva-v21-baseline-c472d11/backend/src backend/.venv/bin/python openspec/changes/standalone-worker-kernel-reuse-v2-1/benchmark/old_runner.py --registry /private/tmp/minerva-v21-baseline-c472d11/backend/registry/operators.yaml --repetitions 30 > /private/tmp/minerva-v21-old-n1.jsonl
```

对 n=2 另起一次独立运行，将 `WOLFRAM_POOL_SIZE=2`、端口映射改为 `8100:8088`，并给 runner 传 `--pool-url http://127.0.0.1:8100`，保存为 `old-n2.jsonl`。另行运行 `old_pid_sampler.py --container <容器名>` 记录进程序列。`old_runner.py --dry-run` 只打印输入哈希和场景，不连接服务。原始结果 JSONL 中的 `elapsed_total_client_ms` 是端到端客户端时间；旧服务未暴露的阶段与单请求 PID 使用 null。缺失原因和统计口径见 [报告](baseline-report.md)。不要把现有 `127.0.0.1:8088` 容器的结果混为固定提交镜像的结果。

实际冷启动及 Engine 身份由 `probe_environment.py --license-dir "$WOLFRAM_LICENSE_DIR" --size 1` 和 `--size 2` 分别发现。它启动并自动停止隔离容器，轮询全部 ready，再通过已预热 kernel 求值 `{$Version, $SystemID}`。镜像依赖可用 `docker run --rm --platform linux/amd64 --entrypoint python3 minerva-v21-baseline:c472d11 -m pip list --format=json` 只读检查；本次容器包版本和宿主客户端版本已记入报告与环境 JSON。
