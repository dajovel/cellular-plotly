import base64
import copy
import json
from pathlib import Path
import tempfile
import unittest

from app import create_app
from src.dashboard import ROOT, instant, quality, events_from_document
from src.generate import generate
from src.parser import decode, parse_log, MAPPED_COMMANDS
from src.replay import (decode_upload, session_from_document, replay_times, frame_events, scene, signal_chart,
                        handovers, T_TRAIL, T_DEVICE, T_BEST)


class ReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.log,cls.document=generate()
        cls.session=session_from_document(cls.document,'dense_5min.parsed.json')
        cls.times=replay_times(cls.session['events'])
        cls.commands=list(cls.document['by_command'])

    def upload_contents(self,text):
        return 'data:text/plain;base64,'+base64.b64encode(text.encode()).decode()

    def test_generator_cadence_duration_and_reproducibility(self):
        self.assertEqual(generate(),(self.log,self.document))
        self.assertEqual(len(self.times),101)
        self.assertEqual((self.times[-1]-self.times[0]).total_seconds(),300)
        self.assertEqual({(b-a).total_seconds() for a,b in zip(self.times,self.times[1:])},{3})
        self.assertTrue(self.document['metadata']['synthetic'])
        self.assertEqual(self.document,parse_log(self.log,'samples/dense_5min.ofono.log'))
        self.assertEqual(set(self.document['by_command']),set(MAPPED_COMMANDS))
        self.assertEqual(len(self.session['events']),1235)
        for event in self.session['events']:
            self.assertEqual(event['warnings'],[],event['payload'])
            self.assertEqual(event['unmapped_values'],[])
        serving=[e for e in self.session['events'] if e['fields'].get('cell_type')=='servingcell']
        self.assertEqual(len({e['fields']['pcid'] for e in serving}),3)
        self.assertGreater(len({e['fields']['rsrp'] for e in serving}),10)
        for metric in ('rsrp','rsrq','rssi','sinr'):
            self.assertGreater(len({e['fields'][metric] for e in serving}),2)

    def test_manual_order_and_other_commands(self):
        fields,tokens,unmapped,warnings=decode('QENG','+QENG: "neighbourcell intra","LTE",1850,11,-12,-99,-75,8,20,7,16,6,44')
        self.assertEqual((fields['rsrq'],fields['rsrp']),(-12,-99))
        self.assertEqual(warnings,[])
        self.assertEqual(decode('CSQ','+CSQ: 20,99')[0],{'rssi':20,'ber':99})
        self.assertEqual(decode('QNWINFO','+QNWINFO: "FDD LTE","22801","LTE BAND 3",1850')[0]['oper'],'22801')
        self.assertEqual(decode('CEREG','+CEREG: 2,1,"1A2B","1A2B301",7','AT+CEREG?')[0]['ci'],'1A2B301')
        self.assertEqual(decode('CEREG','+CEREG: 1,"1A2B","1A2B301",7')[0]['stat'],1)
        self.assertEqual(decode('CSQ','+CSQ: (0-31,99),(0-7,99)','AT+CSQ=?')[0],{})
        self.assertEqual(decode('NEWCOMMAND','+NEWCOMMAND: 1,2')[2],[{'index':0,'value':'1'},{'index':1,'value':'2'}])

    def test_upload_log_envelope_direct_and_failures(self):
        for text,name in ((self.log,'capture.log'),(json.dumps(self.document),'capture.json')):
            session=decode_upload(self.upload_contents(text),name)
            self.assertEqual(len(replay_times(session['events'])),101)
            self.assertTrue(session['synthetic'])
        direct=decode_upload(self.upload_contents(json.dumps(self.document['by_command'])),'capture.json')
        self.assertFalse(direct['synthetic']) # no undocumented inference of provenance
        self.assertEqual(len(direct['events']),1235)
        for text,name in (('bad','a.json'),('ordinary text','a.log'),('{}','a.json'),('hi','a.csv')):
            with self.assertRaises(ValueError):decode_upload(self.upload_contents(text),name)
        with self.assertRaises(ValueError):decode_upload('data:text/plain;base64,%%%','a.log')

    def test_replay_frames_handover_filters_and_missing_values(self):
        first=frame_events(self.session['events'],self.times,0,['QENG'])
        last=frame_events(self.session['events'],self.times,100,['QENG'])
        self.assertEqual(len(first),7)
        self.assertNotEqual(first[1]['fields']['pcid'],last[1]['fields']['pcid'])
        figure,rows,cells,index,info=scene(self.session,self.commands,[20,80],0,20)
        self.assertEqual(index,20)
        self.assertEqual(len(cells),3)
        self.assertEqual(len(figure.data[T_TRAIL].lat),1) # trail respects lower range bound
        self.assertEqual(len(figure.data),13)
        figure,rows,cells,index,info=scene(self.session,[],[0,100],50,20)
        self.assertEqual(cells,[])
        self.assertIsNone(info['best'])  # no serving observation → no best guess
        self.assertEqual(len(figure.data[T_BEST].lat),0)
        self.assertEqual(len(figure.data[T_DEVICE].lat),1)
        self.assertIn('SYNTHETIC',figure.data[T_DEVICE].text[0])
        for value,label in ((-90,'Strong'),(-105,'Moderate'),(-106,'Weak'),(None,'Unavailable'),(float('nan'),'Unavailable')):
            self.assertEqual(quality(value),label)
        golden=session_from_document(json.loads((ROOT/'samples/golden.parsed.json').read_text()),'golden.json')
        _,_,cells,_,_=scene(golden,['QENG'],[0,0],0,20)
        neighbors=[e for e in cells if e['fields']['cell_type'].startswith('neighbour')]
        self.assertEqual(len(neighbors),2)
        self.assertTrue(all('rsrp' not in e['fields'] for e in neighbors))
        self.assertEqual(len(signal_chart(self.session,['QENG'],[0,100],50).data),9)
        self.assertIsNone(instant({'timestamp_iso':'not a date'}))

    def test_uploaded_no_gps_capture_uses_labelled_synthetic_trail(self):
        data=copy.deepcopy(self.session)
        data['demo_route']=None
        for e in data['events']:
            if 'pcid' in e['fields']:e['fields']['pcid']+=100
        fig,_,cells,_,info=scene(data,['QENG'],[0,100],50,20)
        self.assertEqual(len(cells),3)
        self.assertEqual(info['position'][2],'synthetic')
        self.assertEqual(info['confidence'],'none')
        self.assertIn('no GPS',fig.data[T_TRAIL].text[-1])

    def test_handovers_follow_serving_changes(self):
        self.assertEqual(handovers(self.session['events'],self.times),[36,67])

    def test_dash_upload_render_and_playback_http(self):
        app=create_app(ROOT/'samples/dense_5min.parsed.json')
        client=app.server.test_client()
        for endpoint in ('/','/_dash-layout','/_dash-dependencies','/assets/app.css'):
            with client.get(endpoint) as response:self.assertEqual(response.status_code,200)

        def call(fragment,inputs,states=(),changed=None):
            key=fragment if fragment in app.callback_map else next(key for key in app.callback_map if fragment in key)
            outputs=app.callback_map[key]['output']
            spec=lambda o:{'id':o.component_id,'property':o.component_property.split('@')[0]}
            payload={'output':key,'outputs':[spec(o) for o in outputs] if isinstance(outputs,list) else spec(outputs),
                     'inputs':[{'id':i,'property':p,'value':v} for i,p,v in inputs],
                     'state':[{'id':i,'property':p,'value':v} for i,p,v in states],
                     'changedPropIds':[changed or inputs[0][0]+'.'+inputs[0][1]]}
            response=client.post('/_dash-update-component',json=payload)
            self.assertEqual(response.status_code,200,response.data)
            return response.get_json()['response']

        uploaded=call('upload-status',[('upload','contents',self.upload_contents(self.log))],[('upload','filename','test.log')])
        data=uploaded['session']['data']
        self.assertEqual(len(data['events']),1235)
        failed=call('upload-status',[('upload','contents',self.upload_contents('bad'))],[('upload','filename','bad.json')])
        self.assertNotIn('session',failed)
        self.assertIn('REJECTED',failed['upload-status']['children'])
        def render(commands,cursor,changed=None,selection=None,rendered=None):
            return call('cell-map.figure',[('session','data',data),('commands','value',commands),('time-range','value',[0,100]),
                ('cursor','value',cursor),('trail','value',20),('basemap','value','osm'),('tower-mode','value','all'),
                ('selection','data',selection),('follow','value',['on'])],[('map-base','data',rendered)],changed=changed)
        for commands,count in ((self.commands,3),([],0)):
            result=render(commands,50)
            self.assertIn('F51/101',json.dumps(result['time-label']['children']))
            self.assertIn(f'{count} cells',result['status']['children'])
            self.assertIn('SIGNAL SYNTHETIC',json.dumps(result['badges']['children']))
        full=render(self.commands,50)['cell-map']['figure']
        self.assertEqual(sum(len(t['lat']) for t in full['data'][:4]),22545)  # every cached BAKOM site
        signature=render(self.commands,50)['map-base']['data']
        self.assertIn('data',render(self.commands,51,'cursor.value')['cell-map']['figure'])  # no base in browser yet → full
        patched=render(self.commands,51,'cursor.value',rendered=signature)
        self.assertEqual(patched['cell-map']['figure']['__dash_patch_update'],'__dash_patch_update')
        self.assertNotIn(0,[op['location'][1] for op in patched['cell-map']['figure']['operations'] if op['location'][0]=='data'])
        inspector=json.dumps(render(self.commands,50,selection=full['data'][1]['customdata'][0][1])['inspector']['children'])
        for text in ('SELECTED BAKOM SITE','SERVING','CANDIDATES','NEIGHBOURS','AT DUMP','NONE'):
            self.assertIn(text,inspector)
        inputs=[('session','data',data),('time-range','value',[0,100]),('play','n_clicks',1),('clock','n_intervals',1),
                *[(b,'n_clicks',0) for b in ('first','back10','prev','next','fwd10','last','prev-ho','next-ho')],
                ('cell-map','clickData',None),('signals','clickData',None)]
        step=lambda button,cursor,click=None:call('clock.disabled',[i if i[0]!=button else (button,i[1],click or 1) for i in inputs],
            [('cursor','value',cursor),('clock','disabled',True)],f"{button}.{'clickData' if click else 'n_clicks'}")['cursor']['value']
        self.assertEqual([step('next',5),step('prev',5),step('fwd10',5),step('back10',5),step('first',5),step('last',5)],[6,4,15,0,0,100])
        self.assertEqual([step('next-ho',0),step('next-ho',36),step('prev-ho',50),step('next-ho',90)],[36,67,36,90])
        self.assertEqual(step('cell-map',0,{'points':[{'customdata':['frame',42]}]}),42)
        self.assertEqual(step('signals',0,{'points':[{'customdata':['frame',7,99]}]}),7)
        selected=call('selection.data',[('cell-map','clickData',{'points':[{'customdata':['tower',123]}]}),('clear-sel','n_clicks',0)],changed='cell-map.clickData')
        self.assertEqual(selected['selection']['data'],123)
        played=call('clock.disabled',inputs,[('cursor','value',0),('clock','disabled',True)],'play.n_clicks')
        self.assertFalse(played['clock']['disabled'])
        advanced=call('clock.disabled',inputs,[('cursor','value',0),('clock','disabled',False)],'clock.n_intervals')
        self.assertEqual(advanced['cursor']['value'],1)
        stopped=call('clock.disabled',inputs,[('cursor','value',99),('clock','disabled',False)],'clock.n_intervals')
        self.assertTrue(stopped['clock']['disabled'])
        self.assertEqual(stopped['cursor']['value'],100)
        reset=call('clock.disabled',inputs,[('cursor','value',50),('clock','disabled',False)],'session.data')
        self.assertEqual(reset['cursor']['value'],0)
        self.assertTrue(reset['clock']['disabled'])


if __name__=='__main__':unittest.main()
