package Probe with SPARK_Mode is
   State : Integer := 0;
   subtype Small is Integer range 0 .. 10;
   Seed : Integer := 1;
   Spec_Value : Small := Small (Seed);

   procedure Good (Value : in out Integer)
     with Global => null,
          Depends => (Value => Value),
          Pre => Value < Integer'Last,
          Post => Value = Value'Old + 1;

   procedure Bad (Value : in out Integer)
     with Global => null,
          Depends => (Value => Value),
          Post => Value = Value'Old + 2;

   procedure Touch_State (Value : Integer)
     with Global => (Output => State),
          Depends => (State => Value);
end Probe;
