"""완료된 계단 화재의 실제 FDS 발열률·온도 단면을 그림으로 보존한다."""
import argparse
import csv
import json
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.patches import Polygon,Rectangle
import numpy as np


def main(run,font):
    font_manager.fontManager.addfont(str(font))
    plt.rcParams.update({'font.family':font_manager.FontProperties(fname=font).get_name(),
                         'axes.unicode_minus':False,'font.size':11})
    validation=json.loads((run/'validation.json').read_text(encoding='utf8'))
    if validation['status']!='validated':raise ValueError('검증이 완료된 결과만 표시합니다.')
    output=run/'fire_summary.png'
    if output.exists():raise ValueError('기존 그림을 덮어쓸 수 없습니다.')
    config=json.loads((run/'scenario.json').read_text(encoding='utf8'))
    metadata=json.loads((run/'derived/metadata.json').read_text(encoding='utf8'))
    slice_height=metadata['fire']['slice_height_m']['B2']
    with np.load(run/'derived/fields.npz',allow_pickle=False) as data:
        times,x,y,temp=[data[k] for k in ('times','x','y','B2_temperature')]
    with (run/'gaehwasan_hrr.csv').open() as stream:
        next(stream);hrr=[{k:float(v) for k,v in r.items()} for r in csv.DictReader(stream)]
    fig=plt.figure(figsize=(15,9),facecolor='#f8fafc')
    gs=fig.add_gridspec(2,3,height_ratios=[.65,1],hspace=.42,wspace=.22)
    fig.suptitle('6호차 최대 화재로 시작 → 50초에 계단 앞 확대',fontsize=21,fontweight='bold',x=.06,ha='left')
    ax=fig.add_subplot(gs[0,:]);ax.plot([r['Time'] for r in hrr],[r['HRR']/1000 for r in hrr],color='#d9480f',lw=2)
    ax.axvline(50,color='#374151',ls='--');ax.text(58,.6,'계단 신규 진입 차단',fontsize=11)
    ax.set(xlabel='계산 시각(초)',ylabel='실제 총 발열률(MW)',xlim=(0,500),ylim=(0,7))
    ax.grid(alpha=.2);ax.set_title('FDS 계산값 · 지정 화원 합계는 0초 2MW, 80초 이후 6MW',loc='left',fontsize=12)
    floor=next(f for f in config['floors'] if f['id']=='B2')
    stair=next(s for s in config['stairs'] if s['id']=='A_E');px,py,_=stair['path_xyz'][0]
    for col,time in enumerate((50,100,500)):
        ax=fig.add_subplot(gs[1,col]);i=int(np.argmin(abs(times-time)))
        mesh=ax.pcolormesh(x,y,temp[i].T,shading='auto',cmap='inferno',vmin=20,vmax=300,rasterized=True)
        for obstacle in floor['obstacles']:
            ax.add_patch(Polygon(obstacle['polygon'],facecolor='#cbd5e1',edgecolor='#64748b',lw=.7))
        for car in config['train']['cars']:
            ax.plot([car['a'][0],car['b'][0]],[car['a'][1],car['b'][1]],color='#e2e8f0',lw=2)
        stair_x=stair['path_xyz'][-1][0]
        ax.add_patch(Rectangle((stair_x,py-stair['width_m']/2),px-stair_x,stair['width_m'],fill=False,edgecolor='#38bdf8',lw=2))
        ax.plot([px,px],[py-stair['width_m']/2,py+stair['width_m']/2],color='#38bdf8',lw=3)
        ax.text(px-4.8,py,'A_E 계단',color='white',fontsize=11)
        for stage in config['fire']['stages']:
            sx,sy,w,h=stage['rect']
            ax.add_patch(Rectangle((sx,sy),w,h,fill=False,edgecolor='#fb923c',lw=1.5,ls='--'))
        ax.set(xlim=(110,123),ylim=(20,34),aspect='equal',xlabel='X(m)',ylabel='Y(m)')
        ax.set_title(f'{time}초 · 높이 {slice_height:g}m 온도',fontsize=13)
    fig.subplots_adjust(left=.06,right=.91,top=.88,bottom=.12)
    color_ax=fig.add_axes([.93,.15,.012,.34]);fig.colorbar(mesh,cax=color_ax,label='온도(°C) · 300°C 이상은 같은 색')
    fig.text(.06,.035,'지정 화원 시나리오 · 점선은 화원 범위 · 계단 앞 가연물과 발열률은 가정 · 자연 착화 전파를 예측한 결과가 아님',fontsize=10,color='#475569')
    fig.savefig(output,dpi=140);plt.close(fig)
    print(output)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-dir',type=Path,required=True)
    parser.add_argument('--font',type=Path,required=True)
    args=parser.parse_args();main(args.run_dir,args.font)
