"""Observe native report CLI and formatting without Python, with exact reference parity."""
import collections
import datetime as dt
import fnmatch
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import moru_overhead_report as reference
from native_pretool_support import environment, prepare
from support.native_overhead_report import NativeOverheadReport

ROOT=Path(__file__).resolve().parents[1]
STAMP="2026-10-10T00:00:00Z"

def message(identifier,cwd="/work/core",stamp=STAMP):
    return {"type":"assistant","cwd":cwd,"timestamp":stamp,"message":{"id":identifier,
        "usage":{"input_tokens":5,"output_tokens":7},"content":[{"type":"tool_use","id":identifier,
        "name":"Bash","input":{"command":"moru-hook start"}}]}}

class NativeOverheadCliTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory(prefix="native-report-cli-")
        self.addCleanup(temporary.cleanup)
        self.base=Path(temporary.name).resolve()
        self.entry,self.project=prepare(self.base)
        self.env=environment(self.base)
        self.env["COLUMNS"]="80"
        self.empty=self.base/"empty"
        self.empty.mkdir()
        self.projects=self.base/"projects"
        self.projects.mkdir()
        self.timings=self.base/"timings.jsonl"
        self.timings.write_text('{"hook":"start","timings":{"hook_total":2.675}}\n')

    def write(self,path,entries):
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text("\n".join(json.dumps(e,ensure_ascii=False) for e in entries)+"\n")
        return path

    def args(self,*extra):
        return ["--projects-dir",str(self.projects),"--timings",str(self.timings),
                "--moru-root","/work/core","--until","2026-11-08T00:00:00Z",*extra]

    def invoke(self,args,*,backend="auto",empty=True,umask=-1,pass_fds=(),**env):
        return subprocess.run([str(self.entry),"overhead-report",*args],capture_output=True,cwd=self.project,
            env={**self.env,"MORU_LAUNCHER_BACKEND":backend,
                 "PATH":str(self.empty) if empty else os.environ.get("PATH",""),**env},
            timeout=12,umask=umask,pass_fds=pass_fds)

    def parity(self, args, *, reference_projects=None):
        done=self.invoke(args)
        self.assertEqual((0,b""),(done.returncode,done.stderr))
        actual=json.loads(done.stdout)
        now=dt.datetime.fromisoformat(actual["generated_at"])
        previous=Path.cwd()
        try:
            os.chdir(self.project)
            with patch.dict(os.environ,{**self.env,"MORU_LAUNCHER_BACKEND":"python"},clear=True):
                parsed = reference.parse_args(args)
                if reference_projects is not None:
                    parsed.projects_dir = str(reference_projects)
                expected = reference.build_report(parsed, now)
        finally:
            os.chdir(previous)
        self.assertEqual(json.dumps(expected,indent=2,ensure_ascii=False)+"\n",done.stdout.decode())
        return actual,expected

    def test_complete_report_collection_order_filtering_and_subagents(self):
        self.write(self.projects/"p/z.jsonl",[message("z"),message("z")])
        self.write(self.projects/"p/a.jsonl",[message("a",cwd="/work/other")])
        self.write(self.projects/"p/hook-only.jsonl",[{"type":"attachment","attachment":{
            "type":"hook_success","hookEvent":"PreToolUse","command":"moru-hook next",
            "durationMs":3.5,"stdout":"Moru policy note /Users/private"}}])
        self.write(self.projects/"p/.hidden.jsonl",[message("hidden")])
        self.write(self.projects/".hidden/a.jsonl",[message("hidden-project")])
        self.write(self.projects/"p/exclude.jsonl",[message("exclude")])
        self.write(self.projects/"p/session/subagents/agent.jsonl",[message("agent")])
        before={p:p.read_bytes() for p in self.projects.rglob("*.jsonl")}
        actual,_=self.parity(self.args("--include-subagents","--exclude-session","exclude"))
        self.assertEqual(3,actual["all"]["sessions"])
        self.assertEqual(2,actual["moru_core"]["sessions"])
        self.assertEqual(3.5,actual["moru_hook_latency_ms_from_transcripts"]["PreToolUse:next"]["mean"])
        self.assertEqual(before,{p:p.read_bytes() for p in before})

    def test_default_now_window_and_calendar_offset_boundaries(self):
        args=["--projects-dir",str(self.projects),"--timings",str(self.base/"missing"),"--days","1"]
        actual,_=self.parity(args)
        generated=dt.datetime.fromisoformat(actual["generated_at"])
        self.assertEqual(generated,dt.datetime.fromisoformat(actual["window"]["until"]))
        self.assertEqual(generated-dt.timedelta(days=1),dt.datetime.fromisoformat(actual["window"]["since"]))
        for until,days in (("2024-03-01T03:04:05.123+09:00","1"),("2100-03-01T00:00:00Z","1"),
                           ("2000-02-28","-1"),("0001-01-01","0")):
            self.parity([*args,"--until",until,"--days",days])

    def test_mixed_nan_timing_order_without_python(self):
        self.timings.write_text("".join(
            json.dumps({"hook": hook, "timings": {"hook_total": value}}) + "\n"
            for hook, values in (("run", [5, "NaN", 1, 2, 4]), ("insert", [1, 5, 2, "NaN", 3, 4, 0]))
            for value in values
        ))
        self.parity(self.args())

    def test_single_nan_timing_retains_report_without_python(self):
        self.timings.write_text('{"hook":"start","timings":{"hook_total":"NaN"}}\n')
        actual, _ = self.parity(self.args())
        stats = actual["timings_jsonl"]["per_hook_ms"]["start"]
        self.assertEqual(1, stats["n"])
        self.assertTrue(all(math.isnan(stats[key]) for key in ("median", "p90", "mean", "sum")))

    def test_mtime_microsecond_boundaries_match_python(self):
        for epoch in (0,1791504000):
            stamp=dt.datetime.fromtimestamp(epoch,dt.timezone.utc).isoformat()
            for i,delta in enumerate((-1001,-999,-501,-500,-499,-1,0,1,499,500,501,999,1001)):
                path=self.write(self.projects/f"p/m{i}.jsonl",[message(str(i),stamp=stamp)])
                os.utime(path,ns=(epoch*10**9+delta,epoch*10**9+delta))
            self.parity(self.args("--since",stamp))

    def test_clock_terminators_filter_session_turns_without_python(self):
        self.write(self.projects / "p/clock.jsonl", [
            message("old", stamp="2026-10-07T12\0Z"),
            message("in", stamp="2026-10-10T12:15\0+09:00"),
            message("late", stamp="2026-11-09T12:15:23\0-04:30"),
        ])
        actual, _ = self.parity(self.args())
        self.assertEqual(1, actual["all"]["assistant_turns"]["sum"])

    def assert_window_profile(self, until):
        # Without a start, an invalid end triggers Python's timedelta traceback
        # and the launcher falls back before it can emit the ISO diagnostic.
        args = self.args("--since", STAMP, "--until", until)
        native = self.invoke(args)
        python = self.invoke(args, backend="python", empty=False)
        self.assertEqual((python.returncode, python.stderr), (native.returncode, native.stderr))
        if python.returncode:
            self.assertEqual((1, b"", b"--since/--until must be ISO timestamps\n"),
                             (native.returncode, native.stdout, native.stderr))
            return False
        self.assertEqual(json.loads(python.stdout)["window"], json.loads(native.stdout)["window"])
        return True

    def test_fraction_grammar_matches_reference(self):
        for clock in ("12.123", "12:34.123", "12:34:56:123456", "12:34:56.12",
                      "12:34:56.123", "12:34:56,123", "12:34:56+01:02:03.123"):
            with self.subTest(clock=clock):
                self.assert_window_profile("2026-10-10T" + clock)

    def test_calendar_clock_and_offset_formats_match_python_without_fallback(self):
        for until in ("2026-10-10T010203,123456789+013059.25",
                      "2026-10-10☁00:00:00.000001-00:00:00.5",
                      "2026-10-10T2330+01:99",
                      "2026-10-10T01:02:03.1-00:00:01.5",
                      "2026-10-10Z"):
            with self.subTest(until=until):
                if self.assert_window_profile(until):
                    self.parity([*self.args(),"--until",until,"--days","1"])

        self.write(self.projects/"p/a.jsonl",[
            message("inside",stamp="2026-10-10☁01:00:01.123456789+01:00:01.123456"),
            message("early",stamp="2026-10-10T010001,123455+010001.123456"),
        ])
        boundary="2026-10-10T000000+00"
        if not self.assert_window_profile(boundary):
            return
        actual,_=self.parity(self.args("--since",boundary,"--until",boundary))
        self.assertEqual(1,actual["all"]["assistant_turns"]["sum"])

    def test_compact_and_week_dates_include_year_rollover_and_ambiguous_separators(self):
        for until in ("20261010T000000Z","20240229🔥12:34-08",
                      "2020-W01","2020W01","2020-W53-7T0900Z",
                      "2020W537T0900Z","2020-W01-12:34","2020-W01-1-12:34",
                      "2020W0111234","2020W01112345","2020W011112:34",
                      "9999-W52-5","0001-W01-1"):
            with self.subTest(until=until):
                if self.assert_window_profile(until):
                    self.parity(self.args("--until",until,"--days","0"))

        if not self.assert_window_profile("20210103T000000Z"):
            return

        self.write(self.projects/"p/a.jsonl",[
            message("inside",stamp="2020-W53-7T0100+01"),
            message("early",stamp="20210102T235959,999999+00"),
        ])
        actual,_=self.parity(self.args("--since","20210103T000000Z",
                                       "--until","2020W537T000000Z"))
        self.assertEqual(1,actual["all"]["assistant_turns"]["sum"])

    def test_proven_invalid_timestamps_emit_reference_diagnostic(self):
        cases=[["--since","2026-02-30"],["--since","2026-10-10T01:0203"],
               ["--since","2026-10-10Z12:00"],["--since","20210229"],
               ["--since","2021-W53-1"],["--since","2020W018"],
               ["--since","9999-W52-7"],["--since","2020-W01-1🔥🔥12:00"],
               ["--since","2026-10-10T01:00:00.１２"],["--since","2026-10-10T00+24"],
               ["--since",STAMP,"--until","2026-10-10T25:00"]]
        for extra in cases:
            with self.subTest(extra=extra):
                args=self.args(*extra)
                native=self.invoke(args)
                python=self.invoke(args,backend="python",empty=False)
                self.assertEqual((1,b"",b"--since/--until must be ISO timestamps\n"),
                                 (native.returncode,native.stdout,native.stderr))
                self.assertEqual((python.returncode,python.stdout,python.stderr),
                                 (native.returncode,native.stdout,native.stderr))
        args=self.args("--until","invalid")
        native=self.invoke(args,empty=False)
        python=self.invoke(args,backend="python",empty=False)
        self.assertEqual((python.returncode,python.stdout,python.stderr),
                         (native.returncode,native.stdout,native.stderr))

    def test_end_of_day_midnight_respects_build_reference_without_python_on_path(self):
        cases=("20240229T24:00Z","2024-12-31T24-00:00",
               "2020-W53-7T240000,0000009-013059.5",
               "9999-12-31T24:00Z","20240229T24:01Z","20240229T24:00:00.000001Z",
               "20240229T24:00+24:00")
        for until in cases:
            with self.subTest(until=until):
                args=self.args("--since",STAMP,"--until",until)
                native=self.invoke(args)
                python=self.invoke(args,backend="python",empty=False)
                self.assertEqual((python.returncode,python.stderr),(native.returncode,native.stderr))
                if python.returncode == 0:
                    self.assertEqual(json.loads(python.stdout)["window"],json.loads(native.stdout)["window"])
                    self.parity(self.args("--until",until,"--days","1"))
                else:
                    self.assertEqual((1,b""),(native.returncode,native.stdout))

    def test_empty_projects_path_collects_current_directory(self):
        self.write(self.project/"p/a.jsonl",[message("cwd")])
        actual,_=self.parity(self.args("--projects-dir",""))
        self.assertEqual(1,actual["all"]["sessions"])

    def test_project_root_globs_preserve_selection_and_report_order(self):
        def note(label):
            return {"type":"attachment","attachment":{"type":"hook_additional_context",
                    "content":[f"Moru policy note {label}"]}}

        for label,count in (("root-b",1),("root-a",2),("root-한",3),
                            (".root-hidden",4),("root[",5)):
            root=self.base/label/"p"
            self.write(root/"a.jsonl",[note(label),*(message(str(i)) for i in range(count))])
            self.write(root/"s/subagents/agent.jsonl",[note("agent "+label),message("agent")])
            self.write(root/".hidden.jsonl",[message("hidden")])
            self.write(root.parent/".hidden/a.jsonl",[message("hidden")])
        (self.base/"root-alias").symlink_to("root-a",target_is_directory=True)

        cases=[("root-[a-b]",3),("root-?",6),("root-[!a]",4),("root-a*",4),
               (".root-*",4),("[.]root-*",0),("root[",5),("root[[]",5),
               ("root-**",8),("nonexistent*",0),("root-[z-a]",0),
               ("root-[!z-a]",6),("root-[a--b]",1),("root-[a--!]",6),
               ("root-[z-a-b]",1)]
        # Older fnmatch raises for descending ranges. Only the reference gets
        # the equivalent normalized selection; native always sees the raw glob.
        normalized = {
            "root-[z-a]": "nonexistent*", "root-[!z-a]": "root-?",
            "root-[a--b]": "root-b", "root-[a--!]": "root-?", "root-[z-a-b]": "root-[-b]",
        }
        for pattern,count in cases:
            with self.subTest(pattern=pattern):
                reference_projects = None
                try:
                    fnmatch.fnmatchcase("root-a", pattern)
                except re.error:
                    reference_projects = self.base / normalized[pattern]
                actual, _ = self.parity(self.args("--projects-dir", str(self.base / pattern)),
                                        reference_projects=reference_projects)
                self.assertEqual(count,actual["all"]["assistant_turns"].get("sum",0))
        relative=os.path.relpath(self.base,self.project)+"/root-*/p/.."
        actual,_=self.parity(self.args("--projects-dir",relative,"--include-subagents"))
        self.assertEqual(12,actual["all"]["assistant_turns"]["sum"])
        self.assertEqual(5,len(actual["top_policy_notes"]))

    def test_oversized_columns_defers_before_help_output(self):
        for width in ("9223372036854775808","-9223372036854775809"):
            native=self.invoke(["--help"],empty=False,COLUMNS=width)
            python=self.invoke(["--help"],backend="python",empty=False,COLUMNS=width)
            self.assertEqual((python.returncode,python.stdout,python.stderr),
                             (native.returncode,native.stdout,native.stderr))
            native=self.invoke(["--help"],COLUMNS=width)
            self.assertEqual((127,b""),(native.returncode,native.stdout))

    def test_help_and_argument_errors_are_native_and_identical(self):
        cases=[["--help"],["-h"],["--m","--help"],["--days","bad"],
               ["--include-subagents=yes"],["--min-turns"],["--unknown"],["--","value"]]
        for args in cases:
            with self.subTest(args=args):
                native=self.invoke(args)
                python=self.invoke(args,backend="python",empty=False)
                self.assertEqual((python.returncode,python.stdout,python.stderr),
                                 (native.returncode,native.stdout,native.stderr))
        self.parity(self.args("--days","٠_٣٠","--min-turns","+0"))

    def test_json_markdown_formatters_run_without_python(self):
        self.write(self.projects/"p/a.jsonl",[message("a")])
        actual,expected=self.parity(self.args())
        with patch.dict(os.environ,{**self.env,"MORU_LAUNCHER_BACKEND":"python"},clear=True):
            markdown=reference.render_markdown(expected)
        with patch.dict(os.environ,{**self.env,"PATH":str(self.empty)},clear=True):
            native_json=NativeOverheadReport.render(actual,"json")
            native_markdown=NativeOverheadReport.render(actual,"markdown")
        self.assertEqual(json.dumps(expected,indent=2,ensure_ascii=False),native_json)
        self.assertEqual(markdown,native_markdown)

    def test_infinite_timings_and_arithmetic_overflow_render_without_python(self):
        groups={
            "single":[float("inf")],
            "negative":[1.0,"-inf"],
            "opposed":["Infinity",float("-inf")],
            "equal-negative":[float("-inf"),float("-inf")],
            "percentile-overflow":[-1e308,1e308],
            "sum-overflow":[1e308,1e308],
        }
        self.write(self.timings,[
            {"hook":hook,"status":"ok","timings":{"hook_total":value}}
            for hook,values in groups.items() for value in values
        ])
        actual,_=self.parity(self.args())
        summary=actual["timings_jsonl"]["per_hook_ms"]
        self.assertTrue(math.isnan(summary["single"]["median"]))
        self.assertEqual(float("-inf"),summary["negative"]["mean"])
        self.assertTrue(math.isnan(summary["opposed"]["sum"]))
        self.assertTrue(math.isnan(summary["equal-negative"]["p90"]))
        self.assertEqual(float("-inf"),summary["equal-negative"]["sum"])
        self.assertEqual(float("inf"),summary["percentile-overflow"]["p90"])
        self.assertEqual(float("inf"),summary["sum-overflow"]["sum"])

        self.timings.write_text(
            '{"hook":"start","timings":{"hook_total":NaN}}\n'
            '{"hook":"start","timings":{"hook_total":1}}\n'
        )
        self.parity(self.args())

    def test_output_files_use_native_writer_in_reference_order(self):
        self.write(self.projects/"p/a.jsonl",[message("a")])
        out,md=self.base/"report.json",self.base/"report.md"
        out.write_text("x"*10000)
        out.chmod(0o600)
        output_link=self.base/"report-link"
        output_link.symlink_to(out)
        done=self.invoke(self.args("--out",str(output_link)+"/","--md",str(md)),umask=0o027)
        self.assertEqual((0,b"",b""),(done.returncode,done.stdout,done.stderr))
        self.assertTrue(output_link.is_symlink())
        self.assertEqual(0o600,out.stat().st_mode & 0o777)
        self.assertEqual(0o640,md.stat().st_mode & 0o777)
        data=json.loads(out.read_bytes())
        now=dt.datetime.fromisoformat(data["generated_at"])
        with patch.dict(os.environ,{**self.env,"MORU_LAUNCHER_BACKEND":"python"},clear=True):
            expected=reference.build_report(reference.parse_args(self.args()),now)
            self.assertEqual(reference.render_markdown(expected).encode(),md.read_bytes())
        self.assertEqual((json.dumps(expected,indent=2,ensure_ascii=False)+"\n").encode(),out.read_bytes())

        same=self.invoke(self.args("--out",str(md),"--md",str(md)))
        self.assertEqual((0,b"",b""),(same.returncode,same.stdout,same.stderr))
        self.assertTrue(md.read_bytes().startswith(b"#"))
        stdout=self.invoke(self.args("--out=","--md",str(md)))
        self.assertEqual((0,b""),(stdout.returncode,stdout.stderr))
        with patch.dict(os.environ,{"MORU_LAUNCHER_BACKEND":"python"}):
            self.assertEqual(reference.render_markdown(json.loads(stdout.stdout)).encode(),md.read_bytes())

    def test_output_failure_preserves_first_effect_and_never_replays(self):
        out,md=self.base/"report.json",self.base/"report.md"
        missing=self.base/"missing/report.md"
        done=self.invoke(self.args("--out",str(out),"--md",str(missing)))
        self.assertEqual(1,done.returncode)
        self.assertEqual(b"",done.stdout)
        self.assertIn(b"FileNotFoundError",done.stderr)
        self.assertIn(os.fsencode(missing),done.stderr)
        self.assertIn("generated_at",json.loads(out.read_bytes()))

        done=self.invoke(self.args("--out",str(self.projects),"--md",str(md)))
        self.assertEqual((1,b""),(done.returncode,done.stdout))
        self.assertIn(b"IsADirectoryError",done.stderr)
        self.assertFalse(md.exists())
        done=self.invoke(self.args("--md",str(missing)))
        self.assertEqual(1,done.returncode)
        self.assertIn("generated_at",json.loads(done.stdout))

    def test_regular_transcript_and_timing_aliases_match_python_without_fallback(self):
        path=self.write(self.projects/"p/a.jsonl",[message("a")])
        path.with_name("link.jsonl").symlink_to(path.name)
        path.with_name("dangling.jsonl").symlink_to("missing.jsonl")
        root_link=self.base/"projects-link"
        root_link.symlink_to(self.projects.name,target_is_directory=True)
        timing_link=self.base/"timings-link"
        timing_link.symlink_to(self.timings.name)
        args=self.args("--projects-dir",str(root_link),"--timings",str(timing_link))
        actual,_=self.parity(args)
        self.assertEqual(2,actual["all"]["sessions"])
        self.assertEqual(1,actual["timings_jsonl"]["records"])
        actual,_=self.parity([*args,"--exclude-session","link.jsonl"])
        self.assertEqual(1,actual["all"]["sessions"])

    def test_stream_and_inherited_descriptor_aliases_are_not_consumed(self):
        fifo=self.base/"fifo"
        os.mkfifo(fifo)
        alias=self.base/"timings-link"
        alias.symlink_to(fifo.name)
        args=self.args("--timings",str(alias))
        native=self.invoke(args)
        self.assertEqual((127,b""),(native.returncode,native.stdout))
        alias.unlink()
        with self.timings.open("rb",buffering=0) as handle:
            handle.read(1)
            alias.symlink_to(f"/dev/fd/{handle.fileno()}")
            native=self.invoke(args,pass_fds=(handle.fileno(),))
            self.assertEqual((127,b""),(native.returncode,native.stdout))
            self.assertEqual(1,os.lseek(handle.fileno(),0,os.SEEK_CUR))


if __name__=="__main__":
    unittest.main()
