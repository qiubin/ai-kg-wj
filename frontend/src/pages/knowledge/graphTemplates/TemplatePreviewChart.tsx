import { useEffect, useRef } from 'react';
import * as echarts from 'echarts';
import { EMPTY_MODEL, type PageModel, type PropertyItem } from './modelUtils';

interface TemplatePreviewChartProps {
  selectedTemplate: any;
  pageModel: PageModel | null;
  onEditFullNode: () => void;
  onEditItem: (idx: number, propType: 'property' | 'relation') => void;
}

export function TemplatePreviewChart({ selectedTemplate, pageModel, onEditFullNode, onEditItem }: TemplatePreviewChartProps) {
  const chartRef = useRef<HTMLDivElement>(null);
  // 回调随渲染重建；用 ref 转发，避免图表随父组件重渲染被销毁重建。
  const handlersRef = useRef({ onEditFullNode, onEditItem });
  handlersRef.current = { onEditFullNode, onEditItem };

  useEffect(() => {
    const element = chartRef.current;
    if (!element || !selectedTemplate) return;
    let chart: echarts.ECharts | undefined;

    const model = pageModel || EMPTY_MODEL;
    const spokes = [
      ...model.properties.map((p, i) => ({ ...p, __kind: 'property', __index: i })),
      ...model.relations.map((r, i) => ({ ...r, __kind: 'relation', __index: i })),
    ];
    const rootName = selectedTemplate.name || '未命名节点';

    const eNodes: any[] = [
      {
        id: 'root',
        name: rootName.replace(' 图谱模型', '').replace('图谱模型', ''), // 显示短名字
        symbol: 'circle',
        symbolSize: 100,
        itemStyle: { color: '#ee6666', borderColor: '#ea5455', borderWidth: 2, shadowBlur: 10, shadowColor: 'rgba(238, 102, 102, 0.3)' },
        label: { fontSize: 16, fontWeight: 'bold', color: '#fff' }
      }
    ];

    const eLinks: any[] = [];

    spokes.forEach((p, idx) => {
      const isRelation = p.__kind === 'relation';

      // 关系：菱形 (diamond), 柔和黄绿色 或 柔和紫色
      // 属性：圆角矩形 (roundRect), 柔和蓝色
      const color = isRelation ? '#fac858' : '#73c0de';
      const borderColor = isRelation ? '#f8b422' : '#5ab1ef';
      const fontColor = isRelation ? '#333' : '#fff';
      const symbol = isRelation ? 'diamond' : 'roundRect';
      const symbolSize = isRelation ? 70 : [90, 36];

      eNodes.push({
        id: `prop_${idx}`,
        name: p.name,
        symbol: symbol,
        symbolSize: symbolSize,
        itemStyle: { color: color, borderColor: borderColor, borderWidth: 1, shadowBlur: 6, shadowColor: 'rgba(0,0,0,0.1)', borderRadius: 4 },
        label: { fontSize: 13, fontWeight: 'normal', width: 80, overflow: 'truncate', color: fontColor }
      });

      eLinks.push({
        source: 'root',
        target: `prop_${idx}`,
        tooltip: { show: false },
        emphasis: { disabled: true },
        lineStyle: {
          color: isRelation ? '#fac858' : '#a0c5e8',
          width: isRelation ? 2 : 1.5,
          type: isRelation ? 'dashed' : 'solid'
        }
      });
    });

    const option = {
      tooltip: {
        formatter: '{b}'
      },
      animation: false,
      series: [
        {
          type: 'graph',
          layout: 'force',
          data: eNodes,
          links: eLinks,
          roam: true,
          label: {
            show: true,
            position: 'inside',
            formatter: '{b}',
            color: '#fff'
          },
          force: {
            repulsion: 1500,
            edgeLength: [120, 250],
            layoutAnimation: false
          }
        }
      ]
    };

    const fitToCanvas = (chart: echarts.ECharts) => {
      const width = chart.getWidth();
      const height = chart.getHeight();
      const padding = 16;
      if (width <= padding * 2 || height <= padding * 2) return;

      // 缩放连线和节点的间距，节点本身的缩放比例由 ECharts 决定，复测实际边界。
      for (let attempt = 0; attempt < 3; attempt++) {
        const bounds = chart.getZr().storage.getDisplayList(true).reduce<echarts.graphic.BoundingRect | null>(
          (combined, item) => {
            const rect = item.getPaintRect();
            if (!combined) return rect.clone();
            combined.union(rect);
            return combined;
          }, null,
        );
        if (!bounds || (bounds.x >= padding && bounds.y >= padding &&
            bounds.x + bounds.width <= width - padding && bounds.y + bounds.height <= height - padding)) return;

        const centerX = width / 2;
        const centerY = height / 2;
        chart.dispatchAction({
          type: 'graphRoam',
          seriesIndex: 0,
          dx: centerX - bounds.x - bounds.width / 2,
          dy: centerY - bounds.y - bounds.height / 2,
          zoom: Math.min(1, (width - padding * 2) / bounds.width, (height - padding * 2) / bounds.height),
          originX: centerX,
          originY: centerY,
        });
      }
    };

    const editFromChart = (params: echarts.ECElementEvent) => {
      if (params.dataType === 'node' && params.data) {
        chart?.dispatchAction({ type: 'hideTip' });
        const data = params.data as any;
        const nodeId = data.id as string;
        if (nodeId === 'root') {
          handlersRef.current.onEditFullNode();
        } else if (nodeId.startsWith('prop_')) {
          const idx = parseInt(nodeId.split('_')[1], 10);
          const item = spokes[idx] as (PropertyItem & { __kind: string; __index: number }) | undefined;
          if (item) handlersRef.current.onEditItem(item.__index, item.__kind as 'property' | 'relation');
        }
      }
    };

    const updateCanvas = () => {
      const { clientWidth, clientHeight } = element;
      if (clientWidth <= 32 || clientHeight <= 32) return;
      if (!chart) {
        chart = echarts.init(element);
        chart.setOption(option);
        chart.on('click', editFromChart);
      } else {
        if (clientWidth === chart.getWidth() && clientHeight === chart.getHeight()) return;
        chart.dispatchAction({ type: 'hideTip' });
        chart.resize();
      }
      fitToCanvas(chart);
    };
    updateCanvas();
    const observer = new ResizeObserver(updateCanvas);
    observer.observe(element);
    return () => {
      observer.disconnect();
      chart?.dispose();
    };
  }, [selectedTemplate, pageModel]);

  return (
    <div ref={chartRef} style={{ height: 380, background: '#fafafa', borderRadius: 8, marginBottom: 16 }} />
  );
}
