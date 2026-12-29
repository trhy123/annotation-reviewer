"""Run a trusted local YAML/JSON tutorial against one isolated Reviewer."""
from pathlib import Path
import json
import time

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit, QTabWidget
from app.i18n import tr


def run_steps(r, path):
    path = Path(path).resolve()
    text = path.read_text(encoding='utf-8-sig')
    if path.suffix.lower()=='.json':
        document = json.loads(text)
    else:
        import yaml
        document = yaml.safe_load(text)
    steps = document.get('steps') if isinstance(document,dict) else document
    if not isinstance(steps,list) or not steps:
        raise ValueError('Expected a non-empty list of steps.')
    for i, step in enumerate(steps,1):
        if not isinstance(step,dict) or 'action' not in step:
            raise ValueError(f'Step {i} must specify an action.')
        print('Step',i,step.get('action'),flush=True)
        try:
            execute(r,path.parent,step)
        except Exception as error:
            raise RuntimeError(f'Step {i} ({step.get("action")}) failed: {error}') from error


def execute(r, folder, step):
    w = r.w
    action = step['action']
    timeout = float(step.get('timeout',120))
    r.keys = step.get('keys','')
    if step.get('pause_before'):
        r.wait(float(step['pause_before']))
    if step.get('caption'):
        r.say(step['caption'])
    start = r.api.job_serial
    deadline = time.monotonic()+timeout
    errors = []
    prompt = step.get('confirm')
    timer = QTimer(interval=100)
    def answer():
        modal = QApplication.activeModalWidget()
        if not modal:
            return
        # Only explicitly named workflow choices may be accepted.
        if prompt and not errors:
            try:
                info = r.call('window_info',layer='dialog')
                if (info['title']==prompt['title'] and prompt['choice'] in info.get('choices',[])
                        and prompt.get('contains','') in info.get('message','')):
                    timer.stop()
                    r.call('dialog_choice',prompt=info['prompt'],choice=prompt['choice'])
                    return
            except (ValueError,PermissionError):
                pass
        if (not r.encoder and modal.property('reviewerPrompt') is None
                and modal.windowTitle()==tr('Saved') and not prompt):
            try:
                info = r.call('window_info',layer='dialog')
                if len(info.get('choices',[]))==1 and info.get('prompt'):
                    r.call('dialog_choice',prompt=info['prompt'],choice=info['choices'][0])
                    return
            except (ValueError,PermissionError):
                pass
        if time.monotonic()>deadline:
            timer.stop()
            errors.append('Unexpected dialog: '+modal.windowTitle())
            modal.reject()
    timer.timeout.connect(answer)
    timer.start()
    try:
        result = {}
        if action in ('open_video','open_annotation'):
            file = (folder/step['path']).resolve()
            kind = action.removeprefix('open_')
            r.open_source(kind, file)
            field = kind+'_path'
            r.wait(timeout,lambda:getattr(w.session,field,None) and Path(getattr(w.session,field)).resolve()==file
                   and not w.video_index_pending() and not getattr(w,'_active_document_load',None))
        elif action=='select_tab':
            name=step.get('control','command_mode_tabs')
            widget=r.api._widget(name)
            title=step['name']
            index=next((i for i in range(widget.count()) if widget.tabText(i) in (title,tr(title))),None)
            if index is None:
                raise ValueError('Unknown tab: '+title)
            r.control(name,'index',index)
        elif action in ('set','click','control'):
            name=step['control']
            value=step.get('value')
            widget=r.api._widget(name)
            verb=step.get('verb')
            if not verb:
                if action=='click':
                    verb='click'
                elif isinstance(widget,(QComboBox,QTabWidget)):
                    verb='index'
                elif isinstance(widget,QLineEdit):
                    verb,value='text',str(value)
                else:
                    verb='check' if isinstance(value,bool) else 'value'
            result=r.control(name,verb,value) or {}
        elif action=='seek':
            r.seek(int(step['frame']))
        elif action=='wait':
            if 'seconds' in step:
                r.wait(float(step['seconds']))
        elif action=='canvas':
            pts=step['points']
            from ui.region_panel import pixel
            r.move(w.canvas,pixel(w.canvas,*pts[0]).toPoint())
            if r.encoder and step.get('button','left')=='left':
                r.call('canvas',frame=w.current_frame,points=[pts[0]],button='hover')
                r.wait(.22)
            r.down=True
            try:
                if r.encoder:
                    r.wait(.12)
                r.call('canvas',frame=w.current_frame,points=pts,modifiers=step.get('modifiers',[]),
                       button=step.get('button','left'),double=step.get('double',False))
            finally:
                r.down=False
        elif action=='call':
            params=dict(step.get('params',{}))
            if 'path' in params:
                params['path']=str((folder/params['path']).resolve())
            result=r.call(step['operation'],**params) or {}
        else:
            raise ValueError('Unknown action: '+action)
        if isinstance(result,dict) and result.get('status')=='not_started':
            raise RuntimeError('Task did not start.')
        if errors:
            raise RuntimeError(errors[0])
        if prompt:
            r.wait(timeout,lambda:not timer.isActive() or bool(errors))
        if errors:
            raise RuntimeError(errors[0])
        condition=step.get('wait_for',step.get('condition'))
        def done():
            if errors:
                raise RuntimeError(errors[0])
            if QApplication.activeModalWidget() and condition!='dialog_open':
                return False
            for jid in range(start+1,r.api.job_serial+1):
                job=r.call('jobs',job_id=jid)
                if job['status'] in ('failed','cancelled'):
                    raise RuntimeError(job.get('message') or job['status'])
                if job['status']!='completed':
                    return False
            if (w.annotation_commit_busy() or getattr(w,'annotation_save_worker',None)
                    or getattr(w,'_active_edit_worker',None) or w.tracking_controller.busy
                    or w.tracking_controller.curve_busy or w.tracking_controller.curve_committing
                    or w.video_index_pending() or getattr(w,'_active_document_load',None)
                    or w.script_dialog and w.script_dialog.worker is not None):
                return False
            if condition=='video_ready':
                return bool(w.session.video_path and w.canvas.picture_size and w.canvas.overlay_frame_id==w.current_frame)
            if condition=='frame_rendered':
                return w.canvas.overlay_frame_id==w.current_frame
            if condition=='inference_completed':
                return w.inference_process is None and not w.session.working_df.empty
            if condition=='dialog_open':
                return bool(QApplication.activeModalWidget())
            if condition=='tracking_stopped':
                return not w.tracking_controller.running
            if condition not in (None,'idle'):
                raise ValueError('Unknown wait condition: '+str(condition))
            return w.inference_process is None and w.export_worker is None and not w.tracking_controller.running
        r.wait(max(.1,deadline-time.monotonic()),done)
    finally:
        timer.stop()
