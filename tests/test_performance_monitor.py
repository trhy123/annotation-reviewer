from pathlib import Path
from contextlib import nullcontext
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QTextDocument
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from ui.performance_monitor import memory_text
from workers.performance_monitor import ResourceSampler, parse_gpu_metrics, merge_gpu_metrics
from workers.windows_telemetry import aggregate_gpu_counters
import test_settings_roundtrip as fixtures


def plain(label):
    document = QTextDocument()
    document.setHtml(label.text())
    return document.toPlainText()


class PerformanceMonitorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def wait(self, milliseconds):
        deadline=time.monotonic()+milliseconds/1000
        while time.monotonic()<deadline:
            self.app.processEvents()
            QTest.qWait(10)

    def test_gpu_csv_supports_multiple_devices_and_unavailable_values(self):
        data=parse_gpu_metrics('0, GPU A, 75, 1024, 8192\n1, GPU B, [N/A], [Not Supported], 4096\n')
        self.assertEqual(len(data),2)
        self.assertEqual(data[0]['used'],1024**3)
        self.assertEqual(data[0]['utilization'],75)
        self.assertIsNone(data[1]['utilization'])
        self.assertIsNone(data[1]['used'])
        self.assertEqual(memory_text(None),'Unavailable')
        self.assertEqual(memory_text((1024**3,2*1024**3)),'1.0 / 2.0 GiB (50.0%)')

    def test_sampling_is_bounded_and_retains_cpu_when_gpu_fails(self):
        with patch('workers.performance_monitor.shutil.which',return_value='nvidia-smi'), \
             patch('workers.performance_monitor.windows_adapters',return_value=[]):
            sampler=ResourceSampler()
        self.addCleanup(sampler.close)
        with patch('workers.performance_monitor.psutil.cpu_percent',return_value=[12.5,12.5]), \
             patch.object(sampler, 'process_metrics', return_value=dict(pids=[123],cpu=3,memory=10,commit=12,affinity=[0])), \
             patch('workers.performance_monitor.psutil.virtual_memory',return_value=SimpleNamespace(total=100,available=40)), \
             patch('workers.performance_monitor.committed_memory',return_value=(80,200)), \
             patch('workers.performance_monitor.subprocess.run',side_effect=subprocess.TimeoutExpired('nvidia-smi',1)) as run:
            result=sampler.sample()
            sampler.sample()
        run.assert_called_once()
        self.assertEqual(run.call_args.kwargs['timeout'],1)
        self.assertEqual(result['cpu'],12.5)
        self.assertEqual(result['memory'],(60,100))
        self.assertEqual(result['commit'],(80,200))
        self.assertEqual(result['gpus'],[])
        self.assertTrue(result['gpu_error'])

    def test_window_does_not_activate_and_close_pauses_sampling(self):
        sample=self.sample()
        with tempfile.TemporaryDirectory() as folder:
            with fixtures.SettingsRoundtripTests.window(self,Path(folder)/'settings.ini') as window, \
                 patch('workers.performance_monitor.ResourceSampler.sample',return_value=sample) as read:
                window.show()
                self.app.processEvents()
                window.inference_monitor_btn.click()
                self.app.processEvents()
                monitor=window.performance_monitor
                self.assertTrue(monitor.windowFlags()&Qt.WindowType.WindowDoesNotAcceptFocus)
                self.assertTrue(monitor.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))
                self.assertTrue(monitor.thread.isRunning())
                self.wait(1500)
                self.assertEqual(monitor.cpu_choice.currentData(), 'total')
                self.assertIn('10.0%',plain(monitor.values['cpu']))
                self.assertIn('Test GPU',monitor.gpu_choice.itemText(2))
                self.assertIn('30%',plain(monitor.values['gpu']))
                self.assertIn('2.00 GiB',plain(monitor.own_values['memory']))
                monitor.close()
                self.wait(100)
                count=read.call_count
                self.wait(1100)
                self.assertEqual(read.call_count,count)
                self.assertFalse(window.inference_monitor_btn.isChecked())
                window.inference_monitor_btn.click()
                self.wait(1500)
                self.assertGreater(read.call_count,count)
                monitor.shutdown()
                self.assertFalse(monitor.thread.isRunning())

    @staticmethod
    def sample():
        gpus=merge_gpu_metrics([],{},parse_gpu_metrics('0, Test GPU, 15, 1024, 8192\n1, Other GPU, 30, 512, 4096\n'))
        gpus[1]['own']=dict(utilization=10,dedicated=128*1024**2,process_committed=256*1024**2)
        return dict(cpu=10,cpu_values=[5,15],cpu_packages=[[0],[1]],
            own=dict(pids=[123],cpu=3,memory=2*1024**3,commit=3*1024**3,affinity=[1]),
            memory=(4*1024**3,8*1024**3),commit=(5*1024**3,16*1024**3),gpus=gpus,gpu_error='')

    def test_device_selection_and_system_reviewer_columns(self):
        from ui.performance_monitor import PerformanceMonitor
        monitor=PerformanceMonitor()
        self.addCleanup(monitor.shutdown)
        monitor.show()
        monitor.activity.emit(False)
        monitor.show_sample(self.sample())
        monitor.cpu_choice.setCurrentIndex(monitor.cpu_choice.findData(1))
        self.assertEqual(monitor.titles['cpu'].text(), 'CPU 1:')
        self.assertEqual(plain(monitor.values['cpu']),'15.0%')
        self.assertEqual(plain(monitor.own_values['cpu']),'3.0% (total)')
        monitor.cpu_choice.setCurrentIndex(monitor.cpu_choice.findData('used'))
        self.assertNotIn('CPU 0', monitor.titles['cpu'].text())
        monitor.gpu_choice.setCurrentIndex(monitor.gpu_choice.findData('used'))
        self.assertEqual(monitor.titles['gpu'].text(), 'GPU 1:')
        self.assertEqual(plain(monitor.values['gpu']),'30%')
        self.assertEqual(plain(monitor.own_values['gpu']),'10%')
        self.assertEqual(plain(monitor.own_values['gpu_commit']),'0.25 GiB')
        monitor.gpu_choice.setCurrentIndex(monitor.gpu_choice.findData('nvidia:0'))
        self.assertEqual(monitor.titles['gpu'].text(), 'GPU 0:')
        self.assertEqual(plain(monitor.values['gpu']),'15%')
        self.assertEqual(plain(monitor.own_values['gpu']),'N/A')
        monitor.gpu_choice.setCurrentIndex(monitor.gpu_choice.findData('all'))
        self.assertEqual(monitor.titles['vram'].text(), 'VRAM 0:\nVRAM 1:')
        self.assertNotIn('VRAM', plain(monitor.values['vram']))
        self.assertNotIn('VRAM', plain(monitor.own_values['vram']))

    def test_windows_counters_group_by_device_and_busiest_engine_for_own_pids(self):
        device='luid_0x00000000_0x00000123_phys_0'
        result=aggregate_gpu_counters(dict(
            engines={f'pid_1_{device}_eng_0_engtype_3D':20, f'pid_2_{device}_eng_0_engtype_3D#1':30,
                     f'pid_3_{device}_eng_1_engtype_Copy':90},
            dedicated={f'pid_1_{device}':100, f'pid_2_{device}':200, f'pid_3_{device}':1000},
            process_committed={f'pid_1_{device}':400}, committed={device:2000}),{1,2})[device]
        self.assertEqual(result['system_utilization'],90)
        self.assertEqual(result['utilization'],50)
        self.assertEqual(result['dedicated'],300)
        self.assertEqual(result['process_committed'],400)
        self.assertEqual(result['committed'],2000)

    def test_adapter_matching_filters_rdp_aliases_without_guessing_identical_gpus(self):
        adapters=[dict(index=str(i),name='Test GPU',total=100,key=str(i)) for i in range(3)]
        driver=[dict(index='0',name='Test GPU',total=100,used=10,utilization=50)]
        native={'0':dict(system_dedicated=5,system_utilization=15,committed=20)}
        matched=merge_gpu_metrics(adapters,native,driver)
        self.assertEqual(len(matched),1)
        self.assertEqual(matched[0]['nvidia_index'],'0')
        self.assertEqual(matched[0]['utilization'],50)
        native['1']=dict(system_dedicated=6,system_utilization=25)
        matched=merge_gpu_metrics(adapters,native,driver)
        self.assertEqual([gpu['utilization'] for gpu in matched],[15,25])
        self.assertTrue(all('nvidia_index' not in gpu for gpu in matched))
        # A driver GPU remains visible if its WDDM counters are unavailable.
        matched=merge_gpu_metrics(adapters,{'unrelated':{}},driver)
        self.assertEqual(matched[0]['key'],'nvidia:0')
        self.assertEqual(matched[0]['utilization'],50)

    def test_reviewer_totals_include_only_root_and_children(self):
        class Process:
            def __init__(self,pid,cpu,memory):
                self.pid,self.cpu,self.memory=pid,cpu,memory
            def children(self,recursive):
                return [child]
            def oneshot(self):
                return nullcontext()
            def cpu_percent(self,interval):
                return self.cpu
            def memory_info(self):
                return SimpleNamespace(rss=self.memory,private=self.memory*2)
            def cpu_affinity(self):
                return [0,1]
        root,child=Process(101,40,100),Process(102,60,200)
        sampler=ResourceSampler.__new__(ResourceSampler)
        sampler.root,sampler.processes=root,{}
        with patch('workers.performance_monitor.psutil.cpu_count',return_value=2):
            result=sampler.process_metrics()
        self.assertEqual(result['pids'],[101,102])
        self.assertEqual(result['cpu'],50)
        self.assertEqual(result['memory'],300)
        self.assertEqual(result['affinity'],[0,1])


if __name__=='__main__':
    unittest.main()
