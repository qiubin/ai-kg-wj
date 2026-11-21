import { PlusOutlined, DeleteOutlined } from '@ant-design/icons';
import { Button, Col, Form, Input, Row, Select } from 'antd';

const RELATION_PROPERTY_TYPES = [
  { value: 'string', label: '文本' },
  { value: 'textarea', label: '长文本' },
  { value: 'number', label: '数字' },
  { value: 'integer', label: '整数' },
  { value: 'boolean', label: '是 / 否' },
  { value: 'select', label: '单选' },
];

export function RelationPropertyEditor() {
  return (
    <Form.List name="rel_properties">
      {(fields, { add, remove }) => (
        <>
          {fields.map(({ name, key }) => (
            <div key={key}>
              <Row gutter={8} align="top">
                <Col span={7}>
                  <Form.Item label="属性名称" name={[name, 'name']} rules={[{ required: true, whitespace: true, message: '请输入属性名称' }]}>
                    <Input placeholder="用药说明" />
                  </Form.Item>
                </Col>
                <Col span={8}>
                  <Form.Item label="属性编码" name={[name, 'code']} rules={[
                    { required: true, message: '请输入属性编码' },
                    { pattern: /^[A-Za-z_][A-Za-z0-9_]*$/, message: '使用字母、数字或下划线，首位不能是数字' },
                  ]}>
                    <Input placeholder="usage_note" />
                  </Form.Item>
                </Col>
                <Col span={7}>
                  <Form.Item label="类型" name={[name, 'type']} rules={[{ required: true }]}>
                    <Select options={RELATION_PROPERTY_TYPES} />
                  </Form.Item>
                </Col>
                <Col span={2}>
                  <Button type="text" danger icon={<DeleteOutlined />} aria-label="删除关系属性" onClick={() => remove(name)} style={{ marginTop: 30 }} />
                </Col>
              </Row>
              <Form.Item noStyle shouldUpdate>
                {({ getFieldValue }) => getFieldValue(['rel_properties', name, 'type']) === 'select' && (
                  <Form.Item label="可选值" name={[name, 'options']}>
                    <Select mode="tags" tokenSeparators={[',', '，']} placeholder="输入一个选项并按回车" />
                  </Form.Item>
                )}
              </Form.Item>
            </div>
          ))}
          <Button type="dashed" icon={<PlusOutlined />} onClick={() => add({ type: 'string' })}>添加关系属性</Button>
        </>
      )}
    </Form.List>
  );
}
